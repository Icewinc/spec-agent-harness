import { copyText, downloadText } from "../lib";
import type { Run } from "../types";
import { ActionButton } from "./ActionButton";
import { Badge } from "./Badges";

function PackCard({
  title,
  description,
  content,
  filename,
  tone,
  copyLabel,
}: {
  title: string;
  description: string;
  content: string;
  filename: string;
  tone: "primary" | "danger";
  copyLabel: string;
}) {
  const border =
    tone === "danger"
      ? "border-rose-500/30 bg-rose-500/[0.06]"
      : "border-sky-500/25 bg-sky-500/[0.05]";
  const heading =
    tone === "danger" ? "text-rose-200" : "text-sky-200";
  const firstLine = content.split("\n", 1)[0] ?? "";

  return (
    <div className={`rounded-xl border p-4 ${border}`}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className={`text-sm font-semibold ${heading}`}>{title}</h3>
        <Badge tone={tone === "danger" ? "danger" : "info"}>
          {tone === "danger" ? "FUSE_BLOWN" : "PASS"}
        </Badge>
        <span className="text-[11px] text-slate-400">
          {content.length.toLocaleString("zh-CN")} 字符
        </span>
      </div>
      <p className="mt-1 text-xs leading-relaxed text-slate-400">{description}</p>
      {firstLine ? (
        <p className="mt-2 truncate font-mono text-[11px] text-slate-500">
          {firstLine}
        </p>
      ) : null}
      <div className="mt-3 flex flex-wrap gap-2">
        <ActionButton
          label={copyLabel}
          tone={tone}
          onRun={() => copyText(content)}
        />
        <ActionButton
          label="下载 Markdown"
          doneLabel="已开始下载"
          onRun={() => downloadText(filename, content)}
        />
      </div>
      <details className="mt-3">
        <summary className="cursor-pointer text-[11px] text-slate-400 hover:text-slate-200">
          展开完整 Markdown 原文
        </summary>
        <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded-lg border border-white/10 bg-black/40 p-3 font-mono text-[11px] leading-relaxed text-slate-300">
          {content}
        </pre>
      </details>
    </div>
  );
}

export function PackPanel({ run }: { run: Run }) {
  const review = run.review_pack_md;
  const escalation = run.escalation_packet_md;

  if (!review && !escalation) {
    return (
      <p className="rounded-xl border border-dashed border-white/10 px-4 py-6 text-center text-xs text-slate-400">
        该 Run 尚未生成交接包。通过态可运行{" "}
        <code className="font-mono text-slate-300">harness pack-review</code>
        ，熔断态会自动产出 Escalation Packet。
      </p>
    );
  }

  return (
    <div className="space-y-3">
      {review ? (
        <PackCard
          title="Sandwich Review Pack"
          description="Frozen Spec + 全绿门禁报告 + 完整 diff，可直接交给强模型做最终架构与隐性风险审查。"
          content={review}
          filename={`${run.task_id}-review-pack.md`}
          tone="primary"
          copyLabel="一键复制给强模型审查"
        />
      ) : null}
      {escalation ? (
        <PackCard
          title="Escalation Packet"
          description="Spec + git diff + 截断 stderr + 归一化错误签名 + 门禁报告，可直接交给强模型接手诊断。"
          content={escalation}
          filename={`${run.task_id}-escalation.md`}
          tone="danger"
          copyLabel="一键复制给强模型接手诊断"
        />
      ) : null}
    </div>
  );
}
