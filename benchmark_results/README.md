# Benchmark Results

This directory contains results from real ESP32 and gateway hardware runs.

The canonical complete dataset is
`20261223T021500Z_submission_complete/`: 381 summary rows, 381 raw CSV files,
the source-run manifest and logs, and 9 plots. Its 381 runs cover TCP, UDP,
USB serial, MQTT QoS 0/1 and Modbus TCP, including the configured faults and
disconnect tests. See `05_Protocol_Choice_Analysis.md` for the interpretation.
The archive-wide analyzer deduplicates raw copies and regenerates eleven submission
plots plus CSV/JSON statistics under `archive_analysis/`.
It also generates `confusion_style_outcome_matrix.png`. Open
`web/benchmark-results.html` directly for the standalone offline results view.
Earlier partial and supplementary acquisition folders are retained as
provenance; use the canonical folder for submission results. Do not add
loopback or synthetic smoke output as hardware evidence.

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

The canonical dataset references the original source runs in its manifest.
Its `hardware_status` records that the production application was app-flashed
to ESP32 B after benchmarking, with NVS preserved, the image hash verified,
and both boards subsequently connected to the production gateway.
