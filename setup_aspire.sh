#!/bin/bash
# Installs vLLM, downloads the model, submits run_aspire.pbs and waits for it.
# Run on the ASPIRE login node:
#   nohup bash setup_aspire.sh > setup.log 2>&1 &
# Safe to run again after a failure: finished steps are quick or skipped.

SCRATCH=${AML_SCRATCH:-/home/users/ntu/ananyaan/scratch}
ENV_DIR=$SCRATCH/conda_envs/aml
MODEL=Qwen/Qwen3-32B-AWQ
MODEL_DIR=$SCRATCH/models/Qwen3-32B-AWQ
POLL=${AML_POLL:-60}

cd "$(dirname "$0")" || exit 1
STATUS=setup_status.txt
LOCK=.setup_lock
mkdir "$LOCK" 2>/dev/null || { echo "Already running. If it is not, run: rmdir $LOCK"; exit 1; }

STEP="starting"
say()    { STEP="$1"; echo; echo "=== $(date '+%F %T') $1"; echo "RUNNING: $1" > "$STATUS"; }
finish() { code=$?; rmdir "$LOCK" 2>/dev/null
           [ $code -eq 0 ] || { echo "FAILED at: $STEP" | tee "$STATUS"; }; }
trap finish EXIT
trap 'exit 130' INT TERM

# Home is full: keep every cache and temporary file in scratch.
export CONDA_PKGS_DIRS=$SCRATCH/conda/pkgs PIP_CACHE_DIR=$SCRATCH/pip-cache
export XDG_CACHE_HOME=$SCRATCH/cache HF_HOME=$SCRATCH/hf TMPDIR=$SCRATCH/tmp
mkdir -p "$TMPDIR" "$SCRATCH/models" || exit 1

# The connection can drop: be patient, and retry each download step.
export CONDA_REMOTE_READ_TIMEOUT_SECS=180 CONDA_REMOTE_MAX_RETRIES=10
export PIP_RETRIES=10 PIP_DEFAULT_TIMEOUT=180
retry() {
  for try in 1 2 3 4 5; do
    "$@" && return 0
    echo "Attempt $try of 5 failed: $*"
    [ $try -lt 5 ] && sleep "$POLL"
  done
  return 1
}

say "1/5 load conda"
type module >/dev/null 2>&1 || source /etc/profile
module load miniforge3
command -v conda >/dev/null || { echo "conda not found"; exit 1; }
eval "$(conda shell.bash hook)"

say "2/5 create environment and install vLLM"
if ! "$ENV_DIR/bin/python" -m pip --version >/dev/null 2>&1; then
  retry conda create -y -p "$ENV_DIR" python=3.11 || exit 1
fi
conda activate "$ENV_DIR" || exit 1
# ASPIRE runs RHEL 8 (glibc 2.28). vLLM 0.22+ needs llguidance 1.7+, which has no
# ready-made package for it, and compiling it fails with the Cray compiler.
retry python -m pip install --only-binary=:all: "vllm==0.21.0" openai || exit 1
python -c "import torch, vllm, llguidance, xgrammar; print('vLLM', vllm.__version__, 'torch', torch.__version__)" || exit 1

say "3/5 download the model (about 19 GB)"
retry hf download "$MODEL" --local-dir "$MODEL_DIR" || exit 1

say "4/5 submit the GPU job"
for f in aml-job.txt vllm.log; do [ -e "$f" ] && mv "$f" "$f.old"; done
JOB=$(qsub run_aspire.pbs) || exit 1
echo "Job ID: $JOB"

say "5/5 wait for job $JOB"
last=""
while true; do
  state=$(qstat -xf "$JOB" 2>/dev/null | awk '/job_state/ {print $3}')
  [ -n "$state" ] && [ "$state" != "$last" ] && { echo "$(date '+%F %T') job state: $state"; last=$state; }
  [ "$state" = "F" ] && break
  sleep "$POLL"
done
sleep "$((POLL / 6))"      # give PBS time to write the log

echo; echo "----- aml-job.txt"; cat aml-job.txt
if grep -q "ready_for_review" aml-job.txt && ! grep -q "needs_manual_review" aml-job.txt; then
  echo "SUCCESS: cases are ready for review (job $JOB)" | tee "$STATUS"
else
  echo "----- last lines of vllm.log"; tail -50 vllm.log
  STEP="job $JOB ran, but not every case reached ready_for_review"
  exit 1
fi
