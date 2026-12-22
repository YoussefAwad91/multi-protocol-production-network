# Benchmark Results

This directory contains only results from real ESP32 and gateway hardware runs.

Do not keep loopback or synthetic smoke output here.

Each run must use:

```text
benchmark_results/<YYYYMMDD_HHMMSS>/
  manifest.json
  summary.csv
  run.log
  raw/
  plots/
```

Before a hardware run:

```powershell
cd gateway
.venv\Scripts\activate
python -m benchmark.preflight --config ..\config\benchmark.json
```
