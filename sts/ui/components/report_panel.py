"""AI 报告面板：单股诊断与组合诊断共用一套「按钮 → 后台任务 → 轮询 → 展示」。

以前是两份代码：单股页用后台线程 + 15 秒 ``sleep`` 轮询，组合页直接同步阻塞；
状态键也分 ``analysis_*`` / ``portfolio_*`` 两套。现在只有这一份：

- 计算放在后台线程（:mod:`sts.ui.jobs`），页面不再卡住；
- 轮询用 ``st.fragment(run_every=1.5)``，不再 ``time.sleep``；
- 陈旧的报告会明确提示"数据已更新，请重新生成"；
- 决策闸门链 / 下载 / 免责声明只有一份实现。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Tuple

import streamlit as st

from sts.ui import gate_flow, jobs

Result = Tuple[str, str, str, Any]  # (report, engine, notice, extra)


@dataclass
class ReportSpec:
    """一个报告面板的声明式配置。"""

    key: str                      # 会话命名空间，如 "analysis" / "portfolio"
    title: str
    caption: str
    run_label: str
    stale_key: str | Callable[[bool], str]   # 数据指纹；变了就提示重新生成
    compute: Callable[[bool, Any], Result]
    download_name: str
    engine_hint: str = ""
    structured_label: str = ""
    structured_help: str = ""
    structured_default: bool = False
    gate_title: str = "决策闸门链"
    disclaimer: str = "⚠️ 本报告由 AI/规则引擎自动生成，仅供学习研究，不构成任何投资建议。"
    prepare: Optional[Callable[[bool], Any]] = None
    extra: dict = field(default_factory=dict)


def _k(spec: ReportSpec, suffix: str) -> str:
    return f"{spec.key}_{suffix}"


def _trace_of(extra: Any) -> Optional[list]:
    """从两种 extra 形状里取出闸门链：``{decision: {...}}`` 或 ``{trace: [...]}``。"""
    if not isinstance(extra, dict):
        return None
    if "decision" in extra:
        return (extra.get("decision") or {}).get("trace")
    return extra.get("trace")


def _stale(spec: ReportSpec, structured: bool) -> str:
    return spec.stale_key(structured) if callable(spec.stale_key) else spec.stale_key


def _store(spec: ReportSpec, job: dict) -> None:
    st.session_state[_k(spec, "report")] = job.get("report", "")
    st.session_state[_k(spec, "engine")] = job.get("engine", "")
    st.session_state[_k(spec, "notice")] = job.get("notice", "")
    st.session_state[_k(spec, "at")] = job.get("finished_at", "")
    st.session_state[_k(spec, "elapsed")] = job.get("elapsed", 0.0)
    st.session_state[_k(spec, "extra")] = job.get("extra")
    st.session_state[_k(spec, "stale")] = st.session_state.get(_k(spec, "pending_stale"), _stale(spec, False))


@st.fragment(run_every=1.5)
def _poll(spec: ReportSpec, job_id: str) -> None:
    job = jobs.get(job_id)
    if job is None:
        st.session_state.pop(_k(spec, "job"), None)
        st.warning("任务已过期，请重新生成。")
        return
    if job.get("status") != "done":
        st.info("正在生成报告…（后台运行，可继续浏览其它页面）")
        return
    _store(spec, job)
    jobs.pop(job_id)
    st.session_state.pop(_k(spec, "job"), None)
    st.rerun(scope="app")


def _render_gate(spec: ReportSpec, extra: Any) -> None:
    trace = _trace_of(extra)
    if not trace:
        return
    with st.expander(spec.gate_title, expanded=False):
        st.plotly_chart(
            gate_flow.build_gate_figure(trace, title=spec.gate_title),
            width="stretch",
            config={"displaylogo": False},
            key=_k(spec, "gate"),
        )


def render_report_panel(spec: ReportSpec) -> None:
    """渲染一个报告面板（按钮、后台任务、陈旧提示、闸门链、下载）。"""
    st.subheader(spec.title)
    st.caption(spec.caption)
    if spec.engine_hint:
        st.caption("🔧 " + spec.engine_hint)

    structured = spec.structured_default
    if spec.structured_label:
        structured = st.checkbox(
            spec.structured_label,
            value=spec.structured_default,
            key=_k(spec, "structured"),
            help=spec.structured_help or None,
        )

    if st.button(spec.run_label, type="primary", key=_k(spec, "run")):
        for suffix in ("report", "engine", "notice", "at", "elapsed", "extra"):
            st.session_state.pop(_k(spec, suffix), None)
        ctx = spec.prepare(structured) if spec.prepare else None
        st.session_state[_k(spec, "pending_stale")] = _stale(spec, structured)
        st.session_state[_k(spec, "job")] = jobs.start(
            lambda: spec.compute(structured, ctx)
        )

    job_id = st.session_state.get(_k(spec, "job"))
    if job_id:
        _poll(spec, job_id)

    report = st.session_state.get(_k(spec, "report"))
    if not report:
        return

    if st.session_state.get(_k(spec, "stale")) != _stale(spec, structured):
        st.info(f"数据已更新，请重新点击「{spec.run_label}」生成最新报告。")
        return

    meta_line = (
        f"**引擎**：{st.session_state.get(_k(spec, 'engine')) or '—'} · "
        f"**生成时间**：{st.session_state.get(_k(spec, 'at')) or '—'}"
    )
    elapsed = st.session_state.get(_k(spec, "elapsed"))
    if elapsed:
        meta_line += f" · 耗时 {elapsed:.1f}s"
    st.markdown(meta_line)
    if st.session_state.get(_k(spec, "notice")):
        st.warning(st.session_state[_k(spec, "notice")])
    st.markdown(report)
    _render_gate(spec, st.session_state.get(_k(spec, "extra")))
    st.download_button(
        "下载 Markdown 报告",
        data=report,
        file_name=spec.download_name,
        mime="text/markdown",
        key=_k(spec, "download"),
    )
    st.caption(spec.disclaimer)
