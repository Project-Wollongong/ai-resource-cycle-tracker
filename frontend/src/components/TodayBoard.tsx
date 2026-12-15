import { Alert, Space, Typography } from "antd";
import { Link } from "react-router-dom";

import type { TodayBoard as Board, TodayItem, TodayReason } from "../api/types";
import StatusPill, { StatusStripe } from "./StatusPill";

/**
 * The morning briefing: which stocks have something to say, and what it is.
 *
 * A ranking answers "which scores highest", which is not the question asked each
 * morning. This answers "what changed, and does anything need attention" — and
 * names the quiet ones too, so it is clear the whole universe was checked rather
 * than three rows arbitrarily shown.
 */

const LEVEL_TEXT: Record<TodayReason["level"], string> = {
  critical: "严重",
  caution: "注意",
  watch: "关注",
  unconfirmed: "未确证",
};

function Change({ pct }: { pct: number | null }) {
  if (pct === null) return <span className="num" style={{ color: "var(--ink-faint)" }}>—</span>;
  // The sign is carried in the text, not only the colour: roughly one man in
  // twelve cannot separate the two hues.
  const sign = pct > 0 ? "+" : pct < 0 ? "−" : "";
  const color = pct > 0 ? "var(--up)" : pct < 0 ? "var(--down)" : "var(--ink-faint)";
  return (
    <span className="num" style={{ color }}>
      {sign}
      {Math.abs(pct).toFixed(2)}%
    </span>
  );
}

function evidenceLine(reason: TodayReason) {
  const e = reason.evidence ?? {};
  const pairs: [string, unknown][] = [];

  if (reason.kind === "funding") {
    pairs.push(["跑道", `${Number(e.runway_quarters).toFixed(2)} 季度`]);
    if (e.entity_reported != null) pairs.push(["公司自报", `${Number(e.entity_reported).toFixed(2)}`]);
    if (e.source_page != null) pairs.push(["来源", `5B · 第 ${e.source_page} 页`]);
  } else if (reason.kind === "dilution") {
    pairs.push(["配售价", String(e.issue_price)]);
    pairs.push(["前收盘", String(e.prior_close)]);
    pairs.push(["折价", `${Number(e.discount_pct).toFixed(2)}%`]);
  } else if (reason.kind === "resource") {
    pairs.push(["偏差", `${Number(e.variance_pct).toFixed(0)}%`]);
  } else if (reason.kind === "signal") {
    pairs.push(["信号", String(e.signal_type)]);
    const secondary = e.secondary as string[] | undefined;
    if (secondary?.length) pairs.push(["次级", secondary.join(", ")]);
  } else if (reason.kind === "announcement" && e.ann_id) {
    pairs.push(["公告", String(e.ann_id)]);
  }

  if (reason.as_of) pairs.push(["截至", reason.as_of]);
  return pairs;
}

function Reason({ reason }: { reason: TodayReason }) {
  const pairs = evidenceLine(reason);
  // A standing state measured months ago is recessed, so it is never read as
  // something that happened today.
  const standing = reason.kind === "funding" || reason.kind === "dilution" || reason.kind === "resource";

  return (
    <div style={{ paddingTop: 8 }}>
      <Space size={9} align="baseline" wrap style={{ marginBottom: 4 }}>
        <StatusPill
          level={reason.level}
          hint={reason.level === "unconfirmed" ? "回测未能支持该规则，不计入买入确认" : undefined}
        >
          {reason.title}
        </StatusPill>
        {reason.level === "unconfirmed" && (
          <span className="micro">{LEVEL_TEXT[reason.level]}</span>
        )}
      </Space>
      <div style={{ fontSize: 13.5, color: "var(--ink-soft)" }}>{reason.detail}</div>
      {pairs.length > 0 && (
        <div
          className={standing ? "num stale" : "num"}
          style={{ fontSize: 11, color: "var(--ink-faint)", marginTop: 6, display: "flex", flexWrap: "wrap", gap: "4px 16px" }}
        >
          {pairs.map(([key, value]) => (
            <span key={key}>
              <span style={{ color: "var(--ink-soft)" }}>{key}</span> {String(value)}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function Item({ item }: { item: TodayItem }) {
  return (
    <div style={{ display: "flex", border: "1px solid var(--line)", background: "var(--surface)" }}>
      <StatusStripe level={item.top_level} />
      <div style={{ padding: "13px 16px 15px", flex: 1, minWidth: 0 }}>
        <Space size={10} align="baseline" wrap style={{ width: "100%" }}>
          <Link to={`/stocks/${item.code}`} className="num" style={{ fontWeight: 650, fontSize: 15 }}>
            {item.code}
          </Link>
          <span style={{ color: "var(--ink-faint)", fontSize: 13 }}>{item.name}</span>
          <span style={{ marginLeft: "auto" }} className="num">
            {item.last_close?.toFixed(3) ?? "—"} <Change pct={item.day_change_pct} />
          </span>
        </Space>
        {item.reasons.map((reason, index) => (
          <Reason key={`${reason.kind}-${index}`} reason={reason} />
        ))}
      </div>
    </div>
  );
}

function SyncSummary({ board, incomplete }: { board: Board; incomplete: boolean }) {
  const sync = board.sync;
  if (!sync) return null;
  const statuses: Record<string, string> = {
    success: "已完成", partial: "部分完成", failed: "失败", running: "进行中", unknown: "暂无记录",
  };
  const checked = sync.checked_at && new Date(sync.checked_at).toLocaleString("zh-CN", {
    timeZone: "Australia/Sydney", hour12: false,
  });
  const issues = [
    sync.rate_limited && "Yahoo 行情源限流",
    !!sync.instrument_failures?.length && `商品或基准未更新：${sync.instrument_failures.join("、")}`,
    sync.stale_prices.length > 0 &&
      `行情未到预计工作日 ${sync.expected_price_date}：${sync.stale_prices.join("、")}（休市或停牌也可能导致滞后）`,
    sync.announcement_failures.length > 0 && `公告检查失败：${sync.announcement_failures.join("、")}`,
    sync.unchecked.length > 0 && `公告未确认：${sync.unchecked.join("、")}`,
    sync.document_failures > 0 && `文档处理失败 ${sync.document_failures} 份`,
    sync.gaps.length > 0 && `公告可能缺失：${sync.gaps.join("、")}`,
  ].filter(Boolean);
  return (
    <Alert
      showIcon
      type={incomplete || sync.rate_limited ? "warning" : "info"}
      message={`最新行情：${board.as_of ?? "暂无"}　最新公告：${sync.latest_announcement ?? "暂无"}`}
      description={
        <>
          <div>
            最近全量任务：{statuses[sync.status] ?? "未知"}{checked && `（悉尼时间 ${checked}）`}
            {sync.checked_at && ` · 新增公告 ${sync.added} 份 · ${sync.no_new} 支无新增`}
          </div>
          {issues.length > 0 && <div>{issues.join("；")}</div>}
          {!!sync.price_providers?.length && <div>本轮行情来源：{sync.price_providers.join("、")}</div>}
          {!!sync.suspended?.length && <div>停牌，仅跟踪公告：{sync.suspended.join("、")}</div>}
        </>
      }
    />
  );
}

export default function TodayBoard({ board }: { board: Board }) {
  const sync = board.sync;
  const incomplete = !!sync && (sync.status !== "success" || sync.stale_prices.length > 0 ||
    sync.announcement_failures.length > 0 || sync.unchecked.length > 0 || sync.document_failures > 0 ||
    sync.gaps.length > 0 || !!sync.instrument_failures?.length);
  if (!board.as_of) {
    return (
      <Space direction="vertical" size={14} style={{ width: "100%" }}>
        <SyncSummary board={board} incomplete={incomplete} />
        <Alert
          type="info"
          showIcon
          message="还没有行情数据"
            description="请检查最近一次行情采集结果。"
        />
      </Space>
    );
  }

  const count = board.items.length;
  return (
    <Space direction="vertical" size={14} style={{ width: "100%" }}>
      <SyncSummary board={board} incomplete={incomplete} />
      <Space align="baseline" wrap style={{ width: "100%", justifyContent: "space-between" }}>
        <Typography.Title level={4} style={{ margin: 0, letterSpacing: "-0.02em" }}>
          {incomplete ? `按已有数据，${count} 支值得看` :
            count > 0 ? `今天值得看 ${count} 支` : "今天没有需要注意的变化"}
        </Typography.Title>
        <span className="micro">
          {board.as_of} · 已评分 {board.scored}/{board.universe} · 该日重点公告{" "}
          {board.new_announcements}
        </span>
      </Space>

      {board.items.map((item) => (
        <Item key={item.code} item={item} />
      ))}

      {board.quiet.length > 0 && (
        <div
          style={{
            border: "1px dashed var(--line)",
            padding: "11px 15px",
            display: "flex",
            gap: 14,
            flexWrap: "wrap",
            justifyContent: "space-between",
            fontSize: 13,
            color: "var(--ink-faint)",
          }}
        >
          <span>其余 {board.quiet.length} 支{incomplete ? "暂无提示，数据不完整" : "今日无实质变化"}</span>
          <span className="num" style={{ color: "var(--ink-soft)" }}>
            {board.quiet.join("  ")}
          </span>
        </div>
      )}
    </Space>
  );
}
