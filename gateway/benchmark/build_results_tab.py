"""Build a standalone, offline-capable benchmark results webpage."""

from __future__ import annotations

import csv
import html
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ANALYSIS = ROOT / "benchmark_results" / "archive_analysis"
OUT = ROOT / "web" / "benchmark-results.html"
ASSETS = ROOT / "web" / "benchmark-assets"


def read_csv(name: str) -> list[dict[str, str]]:
    path = ANALYSIS / name
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def table(rows: list[dict[str, str]], columns: list[tuple[str, str]]) -> str:
    if not rows:
        return "<p class=\"empty\">No results available.</p>"
    head = "".join(f"<th>{html.escape(label)}</th>" for _key, label in columns)
    body = []
    for row in rows:
        cells = []
        for key, _label in columns:
            value = row.get(key, "")
            if value and key.endswith("_rate_mean") or key == "success_rate_mean":
                try:
                    value = f"{100 * float(value):.3f}%"
                except (TypeError, ValueError):
                    pass
            elif value and key.endswith("_ms_mean"):
                try:
                    value = f"{float(value):.3f}"
                except (TypeError, ValueError):
                    pass
            elif value and key.endswith("_Bps_mean"):
                try:
                    value = f"{float(value):.1f}"
                except (TypeError, ValueError):
                    pass
            cells.append(f"<td>{html.escape(str(value))}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        "<div class=\"table-wrap\"><table>"
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></div>"
    )


def main() -> int:
    source_assets = ANALYSIS
    if ASSETS.exists():
        shutil.rmtree(ASSETS)
    shutil.copytree(source_assets, ASSETS / "archive_analysis")

    protocol_rows = [
        row
        for row in read_csv("protocol_summary.csv")
        if row.get("scope") == "canonical"
        and row.get("fault") == "none"
        and float(row.get("rate_req_hz") or 0) in (10.0, 50.0)
    ]
    fault_rows = [
        row
        for row in read_csv("fault_summary.csv")
        if row.get("scope") == "canonical"
    ]
    condition_rows = [
        row
        for row in read_csv("condition_summary.csv")
        if row.get("scope") == "canonical"
        and row.get("fault") == "none"
        and float(row.get("rate_req_hz") or 0) in (10.0, 50.0)
    ]

    protocol_table = table(protocol_rows, [
        ("protocol", "Protocol"),
        ("fault", "Fault"),
        ("rate_req_hz", "Requested Hz"),
        ("runs", "Runs"),
        ("success_rate_mean", "Success"),
        ("rtt_median_ms_mean", "Median RTT ms"),
        ("rtt_p95_ms_mean", "P95 RTT ms"),
        ("jitter_ms_mean", "Jitter ms"),
        ("goodput_Bps_mean", "Goodput B/s"),
        ("recovery_s_mean", "Recovery s"),
    ])
    fault_table = table(fault_rows, [
        ("protocol", "Protocol"),
        ("fault", "Fault"),
        ("runs", "Runs"),
        ("success_rate_mean", "Success"),
        ("success_rate_ci95_low", "CI95 low"),
        ("success_rate_ci95_high", "CI95 high"),
    ])
    condition_table = table(condition_rows, [
        ("protocol", "Protocol"),
        ("payload_len", "Payload B"),
        ("rate_req_hz", "Requested Hz"),
        ("runs", "Runs"),
        ("success_rate_mean", "Success"),
        ("rtt_median_ms_mean", "Median RTT ms"),
        ("rtt_p95_ms_mean", "P95 RTT ms"),
        ("jitter_ms_mean", "Jitter ms"),
        ("goodput_Bps_mean", "Goodput B/s"),
    ])

    plot_names = [
        ("confusion_style_outcome_matrix.png", "Protocol outcome matrix"),
        ("clean_50hz_latency.png", "50 Hz median and P95 latency"),
        ("clean_50hz_goodput_jitter.png", "50 Hz goodput and jitter"),
        ("latency_by_payload_50hz.png", "Latency by payload"),
        ("goodput_by_payload_and_rate.png", "Goodput by payload and rate"),
        ("latency_goodput_tradeoff_50hz.png", "Latency-goodput trade-off"),
        ("achieved_rate_tracking.png", "Achieved rate tracking"),
        ("tail_latency_inflation.png", "Tail-latency inflation"),
        ("fault_success.png", "Fault success"),
        ("disconnect_recovery.png", "Disconnect recovery"),
        ("p95_by_rate_p64.png", "P95 by rate"),
    ]
    plot_gallery = "".join(
        f'<article class="plot"><h3>{html.escape(title)}</h3>'
        f'<a href="benchmark-assets/archive_analysis/plots/{html.escape(filename)}" target="_blank">'
        f'<img src="benchmark-assets/archive_analysis/plots/{html.escape(filename)}" '
        f'alt="{html.escape(title)}"></a></article>'
        for filename, title in plot_names
    )

    data_links = [
        "deduplicated_runs.csv",
        "protocol_summary.csv",
        "fault_summary.csv",
        "condition_summary.csv",
        "raw_inventory.csv",
        "analysis_inventory.json",
    ]
    data_links_html = "".join(
        f'<li><a href="benchmark-assets/archive_analysis/{name}" target="_blank">{html.escape(name)}</a></li>'
        for name in data_links
    )

    html_text = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Benchmark Results - Offline View</title>
  <style>
    :root {{
      --background:#10142D; --surface:#1C2345; --grid:#40496C;
      --foreground:#F4F5FB; --muted:#B7BDD4; --teal:#35D6C3;
      --gold:#FFC857; --pink:#FF7895;
    }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:var(--background); color:var(--foreground); font-family:Segoe UI,Arial,sans-serif; }}
    main {{ max-width:1500px; margin:auto; padding:24px; }}
    h1 {{ margin:0 0 6px; }} h2 {{ margin-top:32px; border-bottom:1px solid var(--grid); padding-bottom:8px; }}
    .subtitle {{ color:var(--muted); margin-bottom:18px; }}
    .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; }}
    .card {{ background:var(--surface); border:1px solid var(--grid); border-radius:8px; padding:14px; }}
    .card b {{ color:var(--teal); font-size:20px; display:block; }}
    .plot-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:14px; }}
    .plot {{ background:var(--surface); border:1px solid var(--grid); border-radius:8px; padding:12px; }}
    .plot h3 {{ margin:0 0 8px; }} .plot img {{ width:100%; height:auto; border-radius:4px; }}
    .table-wrap {{ overflow:auto; background:var(--surface); border:1px solid var(--grid); border-radius:8px; }}
    table {{ width:100%; border-collapse:collapse; white-space:nowrap; }}
    th,td {{ border-bottom:1px solid var(--grid); padding:8px 10px; text-align:right; }}
    th {{ color:var(--gold); background:var(--surface); position:sticky; top:0; }}
    th:first-child,td:first-child {{ text-align:left; }}
    tr:hover td {{ background:rgba(53,214,195,.06); }}
    .empty {{ color:var(--muted); }}
    ul {{ line-height:1.8; }} a {{ color:var(--teal); }}
    @media(max-width:700px) {{ main{{padding:12px}} .plot-grid{{grid-template-columns:1fr}} }}
  </style>
</head>
<body>
<main>
  <h1>Benchmark Results</h1>
  <p class="subtitle">Offline submission view - 381 canonical runs, all local images and CSV/JSON evidence.</p>
  <div class="cards">
    <div class="card"><b>381</b>Canonical runs</div>
    <div class="card"><b>6</b>Tested transports</div>
    <div class="card"><b>859</b>Raw CSV files scanned</div>
    <div class="card"><b>478</b>Unique raw files</div>
  </div>

  <h2>Confusion-style outcome and comparisons</h2>
  <div class="plot-grid">{plot_gallery}</div>

  <h2>Protocol summary</h2>
  {protocol_table}

  <h2>Fault summary</h2>
  {fault_table}

  <h2>Canonical condition matrix</h2>
  {condition_table}

  <h2>Raw data and reproducibility files</h2>
  <ul>{data_links_html}</ul>
</main>
</body>
</html>
"""
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html_text, encoding="utf-8")
    print(f"Wrote offline benchmark tab: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
