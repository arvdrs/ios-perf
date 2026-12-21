"""Plain-language findings for the report and the Word summary.

Only facts from the data; a metric that was not measured is said to be not measured, never
described as fine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from ios_perf.reports.context import count, fmt_clock, fmt_num

if TYPE_CHECKING:
    from ios_perf.model import Energy
    from ios_perf.reports.context import ReportContext

#: Memory growth at or above this is called out as an issue.
MEMORY_GROWTH_ISSUE_PCT = 50.0


def _peak(df: pd.DataFrame, col: str) -> tuple[float, float] | None:
    """(value, run second) of a column's maximum."""
    if col not in df.columns or "elapsed_s" not in df.columns:
        return None
    values = pd.to_numeric(df[col]).astype("float64").to_numpy()
    if np.isnan(values).all():
        return None
    i = int(np.nanargmax(values))
    return float(values[i]), float(pd.to_numeric(df["elapsed_s"]).to_numpy()[i])


def _limit_sentence(name: str, value: str, status: str, warn: str, error: str) -> str:
    if status == "fail":
        return f"{name}: {value}, above the error level ({error})."
    return f"{name}: {value}, above the warning level ({warn})."


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def build(ctx: ReportContext) -> None:
    r = ctx.result
    rep = r.report
    df = ctx.timeseries
    counts = ctx.counts
    measured = counts["pass"] + counts["warn"] + counts["fail"]

    # -- limits ------------------------------------------------------------------------------
    limit_lines = [
        _limit_sentence(
            row.name,
            fmt_num(row.value, 2, row.unit),
            row.status,
            fmt_num(row.warn, 2, row.unit),
            fmt_num(row.error, 2, row.unit),
        )
        for row in sorted(ctx.audits, key=lambda a: a.status != "fail")
        if row.status in ("fail", "warn")
    ]
    ctx.top_issues.extend(limit_lines)

    conclusion = [f"{counts['pass']} of {measured} measured results are within their limits."]
    conclusion.extend(limit_lines)
    not_measured = [a.name for a in ctx.audits if a.status == "not_measured"]
    if not_measured:
        conclusion.append(f"Not measured: {_join(not_measured)}.")

    # -- memory ------------------------------------------------------------------------------
    g = rep.memory.growth
    if g.pct is not None and g.startMb is not None and g.endMb is not None:
        sentence = (
            f"Memory (footprint) grew from about {fmt_num(g.startMb, 1)} MB at the start to "
            f"{fmt_num(g.endMb, 1)} MB at the end ({g.pct:+.0f} %)."
        )
        if g.pct >= MEMORY_GROWTH_ISSUE_PCT:
            ctx.top_issues.append(sentence)
            conclusion.append(sentence)

    # -- network -----------------------------------------------------------------------------
    net = ctx.network
    if net is not None:
        s = net.summary
        net_line = (
            f"{count(s.requests, 'network request')}: {net.ok_2xx:,} returned 2xx, "
            f"{count(net.redirects_3xx, 'was a redirect', 'were redirects')} and "
            f"{s.failed:,} failed (HTTP 4xx/5xx or no response). Average duration "
            f"{fmt_num((s.avg_ms or 0) / 1000, 2)} s, "
            f"95th percentile {fmt_num((s.p95_ms or 0) / 1000, 2)} s."
            if s.avg_ms is not None and s.p95_ms is not None
            else f"{count(s.requests, 'network request')}, {s.failed:,} failed."
        )
        conclusion.append(net_line)
        ctx.network_text.append(net_line)
        if s.failed:
            ctx.top_issues.append(f"{s.failed:,} of {count(s.requests, 'network request')} failed.")
        if net.slow_count:
            # Only requests over the limit: listing faster ones under "the slowest" misled.
            over = [q for q in net.slowest if (q.time_ms or 0) > net.slow_threshold_ms][:3]
            slowest = "; ".join(
                f"{q.method} {q.host} ({fmt_num((q.time_ms or 0) / 1000, 2)} s)" for q in over
            )
            took = count(net.slow_count, "request took", "requests took")
            line = (
                f"{took} longer than {net.slow_threshold_ms / 1000:g} s: {slowest}."
                if net.slow_count == len(over)
                else f"{took} longer than {net.slow_threshold_ms / 1000:g} s. "
                f"The slowest: {slowest}."
            )
            ctx.network_text.append(line)
            ctx.top_issues.append(line)
        if net.hosts:
            ctx.network_text.append(
                "Busiest hosts: "
                + "; ".join(
                    f"{h.host} ({count(h.requests, 'request')}, {fmt_num(h.response_kb, 1)} KB, "
                    f"average {fmt_num((h.avg_ms or 0) / 1000, 2)} s)"
                    for h in net.hosts[:3]
                )
                + "."
            )
    elif not r.availability.har:
        if r.conditions.proxy and r.source is None:
            ctx.network_text.append(
                "The HAR proxy ran but saw no requests (was the iPhone's Wi-Fi proxy set to it?), "
                "so request-level results are not measured."
            )
        else:
            ctx.network_text.append(
                "No HAR was captured, so request-level results are not measured."
            )

    # -- diagnostics -------------------------------------------------------------------------
    d = ctx.diagnostics
    dt = ctx.diagnostics_text
    if d.syslog_available and d.entries == 0:
        dt.append("The device log has no entries from the app or about it during the run.")
    elif d.syslog_available:
        dt.append(
            f"The device log has {count(d.entries, 'entry', 'entries')} over "
            f"{fmt_clock(d.span_s)}, with {count(d.error_lines, 'error line')} and "
            f"{count(d.warning_lines, 'warning')}."
        )
        if d.errors_by_process:
            top = d.errors_by_process
            first = f"{top[0][0]} ({top[0][1]:,} of {d.error_lines:,})"
            rest = f", then {top[1][0]} ({top[1][1]:,})" if len(top) > 1 else ""
            dt.append(f"Most error lines come from {first}{rest}.")
        if d.app_process:
            app_line = (
                f"{ctx.header.app} ({d.app_process}) logged {count(d.app_lines, 'line')}, "
                f"{d.app_error_lines:,} of them "
                f"{'an error' if d.app_error_lines == 1 else 'errors'}."
            )
            dt.append(app_line)
            conclusion.append(app_line)
            if d.app_error_lines:
                ctx.top_issues.append(app_line)
            if d.system_errors_about_app:
                dt.append(
                    f"{count(d.system_errors_about_app, 'error line')} from system processes "
                    f"{'mentions' if d.system_errors_about_app == 1 else 'mention'} "
                    f"{ctx.header.app}."
                )
        else:
            dt.append("The app's process could not be identified in the device log.")
    else:
        dt.append("No device log was captured.")
    if r.availability.crashlogs or d.crash_reports:
        if d.crash_reports:
            n_crash = len(d.crash_reports)
            line = f"{count(n_crash, 'crash report')} {'was' if n_crash == 1 else 'were'} found."
            dt.append(line)
            conclusion.append(line)
            ctx.top_issues.insert(0, line)
        else:
            dt.append("No crash reports were found.")
            conclusion.append("No crash reports were found.")
    else:
        dt.append("Crash reports were not collected.")

    # -- behaviour ---------------------------------------------------------------------------
    b = ctx.behaviour
    b.append(f"Test length: {fmt_clock(r.durationS)} (minutes:seconds).")
    if g.pct is not None:
        b.append(
            f"Memory (footprint) went from about {fmt_num(g.startMb, 1)} MB to "
            f"{fmt_num(g.endMb, 1)} MB ({g.pct:+.0f} %), averaged over the first and last "
            f"{g.windowS} s."
        )
    fp = rep.memory.footprintMb
    if fp.max is not None and fp.avg:
        b.append(
            f"Peak memory was {fmt_num(fp.max)} MB, {(fp.max / fp.avg - 1) * 100:.0f} % above "
            f"the average of {fmt_num(fp.avg)} MB."
        )
    if rep.cpu.avg is not None:
        peak = _peak(df, "cpu_pct")
        when = f" at {fmt_clock(peak[1])}" if peak else ""
        b.append(
            f"App CPU averaged {fmt_num(rep.cpu.avg)} % (p90 {fmt_num(rep.cpu.p90)} %), "
            f"peaking at {fmt_num(rep.cpu.max)} %{when}; normalization: {rep.cpu.normalization}."
        )
    fr = rep.frames
    if fr.fpsActive.avg is not None:
        b.append(
            f"The screen was active for {fr.activeSeconds:,} s and idle for {fr.idleSeconds:,} s. "
            f"While active it rendered {fmt_num(fr.fpsActive.avg, 1)} FPS on average "
            f"(p10 {fmt_num(fr.fpsActive.p10, 0)}); counting idle seconds as 0 gives "
            f"{fmt_num(fr.fpsAll.avg, 1)} FPS."
        )
    if fr.frozenFrames is not None and fr.dragSeconds:
        b.append(
            f"A finger was dragging on the screen for {fmt_num(fr.dragSeconds, 1)} s; in that time "
            f"the screen froze (no new frame for ≥ 0.7 s) {count(fr.frozenFrames, 'time')}, "
            f"{fr.hangs or 0:,} of them for ≥ 2 s (hangs)."
        )
    elif fr.dragSeconds == 0:
        b.append(
            "Frozen frames and hangs were not measured: nobody dragged on the screen, and they "
            "can only be seen while a finger moves."
        )
    if fr.hangs:
        ctx.top_issues.append(
            f"The app hung {count(fr.hangs, 'time')}: no new frame for ≥ 2 s while a finger was "
            "dragging on the screen."
        )
    elif fr.frozenFrames:
        ctx.top_issues.append(
            f"The screen froze {count(fr.frozenFrames, 'time')} (no new frame for ≥ 0.7 s) while a "
            "finger was dragging on the screen."
        )
    dm = rep.device_memory
    if dm.usedMb.avg is not None and dm.totalMb:
        b.append(
            f"Device memory in use averaged {dm.usedMb.avg / 1000:.2f} GB of "
            f"{dm.totalMb / 1000:.0f} GB ({dm.usedMb.avg / dm.totalMb * 100:.0f} %)."
        )
    c = r.conditions
    if c.tempStartC is not None and c.tempEndC is not None:
        b.append(
            f"Temperature went from {c.tempStartC:.1f} °C to {c.tempEndC:.1f} °C "
            f"({c.tempEndC - c.tempStartC:+.1f} °C); peak {fmt_num(rep.thermal.maxC, 1)} °C."
        )
    bat = rep.battery
    if bat.consumedMah is not None:
        pct = f" ({fmt_num(bat.consumedPct)} % of capacity)" if bat.consumedPct is not None else ""
        est = ", estimated app share" if bat.appShareEstimated else ""
        b.append(f"Battery consumed: {fmt_num(bat.consumedMah)} mAh{pct}{est}.")
    b.extend(energy_lines(rep.energy))
    if rep.network.rxKbTotal is not None:
        b.append(
            f"The app downloaded {fmt_num(rep.network.rxKbTotal)} KB and uploaded "
            f"{fmt_num(rep.network.txKbTotal)} KB."
        )
        for col, word in (("net_rx_kb", "download"), ("net_tx_kb", "upload")):
            burst = _peak(df, col)
            if burst:
                b.append(
                    f"The largest {word} burst was {fmt_num(burst[0])} KB at {fmt_clock(burst[1])}."
                )
    if rep.disk_io.readMbTotal is not None:
        b.append(
            f"Disk activity: {fmt_num(rep.disk_io.readMbTotal)} MB read and "
            f"{fmt_num(rep.disk_io.writeMbTotal)} MB written."
        )

    ctx.conclusion = conclusion


def energy_lines(e: Energy) -> list[str]:
    """Plain-language energy-impact sentence(s); empty when the gauge was not captured."""
    if e.impact.avg is None:
        return []
    line = (
        f"Energy impact (Xcode's per-app score, not mAh) averaged {fmt_num(e.impact.avg, 0)}, "
        f"p90 {fmt_num(e.impact.p90, 0)}, peak {fmt_num(e.impact.max, 0)}."
    )
    whole = sum(e.breakdown.get(k, 0.0) for k in ("cpu", "gpu", "display", "network", "location"))
    if whole > 0:
        parts = sorted(
            ((v, k) for k, v in e.breakdown.items() if k != "overhead" and v / whole >= 0.01),
            reverse=True,
        )
        line += " Most of it: " + ", ".join(f"{k} {v / whole * 100:.0f} %" for v, k in parts) + "."
    return [line]
