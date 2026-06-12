import os

# Runtime hook for torch/OpenMP duplicate runtime issue on some Windows/conda setups.
# This mirrors the build-time env setup in main.spec.
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("OMP_NUM_THREADS", "1")

