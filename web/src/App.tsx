import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Badge } from "./components/Badges";
import { Esp32PanicWorkbench } from "./components/Esp32PanicWorkbench";
import { PlatformPanel } from "./components/PlatformPanel";
import { PowerDvtWorkbench } from "./components/PowerDvtWorkbench";
import { RunDetail } from "./components/RunDetail";
import { RunSelector } from "./components/RunSelector";
import {
  DOMAIN_FILTERS,
  defaultTaskId,
  filterRuns,
  parseRunBundle,
} from "./lib";
import type { RunBundle } from "./types";

type ActiveTab = "dvt" | "esp32" | "audit";

interface Notice {
  kind: "ok" | "error";
  text: string;
}

// Live mode stays off unless VITE_RD_GATE_API_BASE is configured explicitly, so
// the GitHub Pages build never tries to reach a local HTTP API from HTTPS.
const PLATFORM_API_BASE = (import.meta.env.VITE_RD_GATE_API_BASE ?? "").trim();

const NOTICE_STYLES = {
  ok: "border-emerald-500/30 bg-emerald-500/10 text-emerald-200",
  error: "border-rose-500/30 bg-rose-500/10 text-rose-200",
} as const;

const TABS: { id: ActiveTab; label: string; subtitle: string }[] = [
  {
    id: "dvt",
    label: "1. 电源参数与换料体检",
    subtitle: "输入 10 项指标或换料备注，实时看红黄绿灯拦截",
  },
  {
    id: "esp32",
    label: "2. ESP32 死机日志诊断",
    subtitle: "粘贴串口崩溃日志，核对现行官方勘误页码",
  },
  {
    id: "audit",
    label: "3. 审计回放与本地导入",
    subtitle: "查看历史录制任务、导入本地报告或连本地服务",
  },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<ActiveTab>("dvt");
  const [bundle, setBundle] = useState<RunBundle | null>(null);
  const [source, setSource] = useState<"demo" | "local">("demo");
  const [domain, setDomain] = useState<string>("all");
  const [selectedTaskId, setSelectedTaskId] = useState<string>("");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [loading, setLoading] = useState(true);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const loadDemo = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(
        `${import.meta.env.BASE_URL}demo_bundle.json`,
        { cache: "no-store" },
      );
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const parsed = parseRunBundle(await response.text());
      setBundle(parsed);
      setSource("demo");
      setDomain("all");
      setSelectedTaskId(defaultTaskId(parsed.runs));
      setNotice(null);
    } catch (error) {
      setNotice({
        kind: "error",
        text: `内置示例加载失败：${
          error instanceof Error ? error.message : "未知错误"
        }`,
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadDemo();
  }, [loadDemo]);

  const visibleRuns = useMemo(
    () => (bundle ? filterRuns(bundle.runs, domain) : []),
    [bundle, domain],
  );
  const selectedRun = useMemo(() => {
    if (visibleRuns.length === 0) {
      return null;
    }
    return (
      visibleRuns.find((run) => run.task_id === selectedTaskId) ?? visibleRuns[0]
    );
  }, [visibleRuns, selectedTaskId]);

  async function handleFile(file: File | undefined) {
    if (!file) {
      return;
    }
    try {
      const parsed = parseRunBundle(await file.text());
      setBundle(parsed);
      setSource("local");
      setDomain("all");
      setSelectedTaskId(defaultTaskId(parsed.runs));
      setNotice({
        kind: "ok",
        text: `已导入本地运行记录：${parsed.runs.length} 条。数据只在你的浏览器里处理，没有上传。`,
      });
    } catch (error) {
      setNotice({
        kind: "error",
        text: `导入失败：${error instanceof Error ? error.message : "未知错误"}`,
      });
    } finally {
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  }

  return (
    <div className="min-h-screen bg-[#070b14] text-slate-100">
      <div
        className="pointer-events-none fixed inset-0 bg-[radial-gradient(ellipse_at_top,rgba(56,189,248,0.10),transparent_60%)]"
        aria-hidden="true"
      />

      <header className="sticky top-0 z-20 border-b border-white/10 bg-[#070b14]/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 lg:px-8">
          <div className="flex items-center gap-3">
            <div className="grid h-9 w-9 place-items-center rounded-xl bg-gradient-to-br from-sky-400 to-cyan-600 text-xs font-bold text-slate-950">
              SA
            </div>
            <div>
              <p className="text-sm font-semibold tracking-tight">
                研发安全护栏 · 交互工作台
              </p>
              <p className="text-[11px] text-slate-400">
                直接填参数、粘日志，实时体验确定性规则拦截与官方页码溯源
              </p>
            </div>
          </div>

          <nav className="flex flex-wrap gap-1.5" aria-label="功能切换">
            {TABS.map((tab) => {
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveTab(tab.id)}
                  title={tab.subtitle}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                    active
                      ? "border-sky-400/50 bg-sky-500/20 text-sky-100"
                      : "border-white/10 bg-white/[0.03] text-slate-300 hover:bg-white/10"
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </nav>
        </div>
      </header>

      <main className="relative mx-auto max-w-7xl space-y-6 px-4 py-6 lg:px-8">
        {activeTab === "dvt" ? <PowerDvtWorkbench /> : null}
        {activeTab === "esp32" ? <Esp32PanicWorkbench /> : null}

        {activeTab === "audit" ? (
          <div className="space-y-6">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-white/[0.03] px-4 py-3">
              <div>
                <p className="text-xs font-medium text-slate-200">
                  高级审计回放与本地运行记录导入（{source === "demo" ? "内置真实示例" : "本地导入"}）
                </p>
                <p className="mt-0.5 text-[11px] text-slate-400">
                  用于查看系统真实录制过的越界熔断/自愈通关轨迹，或导入本地 harness export-ui 导出的 JSON。
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".json,application/json"
                  className="sr-only"
                  onChange={(event) => {
                    void handleFile(event.target.files?.[0]);
                  }}
                />
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  className="rounded-lg border border-sky-400/40 bg-sky-500/15 px-3 py-1.5 text-xs font-medium text-sky-200 transition-colors hover:bg-sky-500/25"
                >
                  导入本地运行记录
                </button>
                <button
                  type="button"
                  onClick={() => {
                    void loadDemo();
                  }}
                  className="rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-xs font-medium text-slate-200 transition-colors hover:bg-white/10"
                >
                  重置内置示例
                </button>
              </div>
            </div>

            {notice ? (
              <div
                className={`flex items-start justify-between gap-3 rounded-xl border px-4 py-3 text-xs leading-relaxed ${NOTICE_STYLES[notice.kind]}`}
              >
                <span>{notice.text}</span>
                <button
                  type="button"
                  onClick={() => setNotice(null)}
                  className="shrink-0 text-current/70 hover:text-current"
                  aria-label="关闭提示"
                >
                  ×
                </button>
              </div>
            ) : null}

            {loading ? (
              <p className="py-20 text-center text-sm text-slate-400">
                正在加载内置示例…
              </p>
            ) : bundle === null ? (
              <div className="space-y-3 py-20 text-center">
                <p className="text-sm text-slate-300">内置示例不可用</p>
                <button
                  type="button"
                  onClick={() => {
                    void loadDemo();
                  }}
                  className="rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-xs text-slate-200 hover:bg-white/10"
                >
                  重新加载
                </button>
              </div>
            ) : (
              <>
                <section className="space-y-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="mr-1 text-[11px] uppercase tracking-wider text-slate-500">
                      场景
                    </span>
                    {DOMAIN_FILTERS.map((filter) => {
                      const active = domain === filter.value;
                      return (
                        <button
                          key={filter.value}
                          type="button"
                          onClick={() => setDomain(filter.value)}
                          className={`flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition-colors ${
                            active
                              ? "border-white/30 bg-white text-slate-950"
                              : "border-white/10 bg-white/[0.03] text-slate-300 hover:bg-white/10"
                          }`}
                        >
                          {filter.label}
                          {"primary" in filter && filter.primary ? (
                            <Badge tone={active ? "neutral" : "info"}>主推</Badge>
                          ) : null}
                        </button>
                      );
                    })}
                    <span className="ml-auto text-[11px] text-slate-500">
                      {bundle.runs.length} 条运行记录 · 数据格式 {bundle.schema_version}
                    </span>
                  </div>

                  {visibleRuns.length === 0 ? (
                    <p className="rounded-xl border border-dashed border-white/10 px-4 py-10 text-center text-xs text-slate-400">
                      当前场景没有可展示的运行记录。
                    </p>
                  ) : (
                    <RunSelector
                      runs={visibleRuns}
                      selectedTaskId={selectedRun?.task_id ?? ""}
                      onSelect={setSelectedTaskId}
                    />
                  )}
                </section>

                {selectedRun ? (
                  <RunDetail
                    run={selectedRun}
                    generatedAt={bundle.generated_at}
                    source={source}
                  />
                ) : null}

                {PLATFORM_API_BASE ? (
                  <PlatformPanel apiBase={PLATFORM_API_BASE} />
                ) : null}
              </>
            )}
          </div>
        ) : null}
      </main>

      <footer className="relative border-t border-white/5 px-4 py-6 text-center text-[11px] leading-relaxed text-slate-500 lg:px-8">
        纯网页交互工作台 · 零后台服务器 · 所有计算与文件导入均在浏览器本地完成，不会上传任何数据。
      </footer>
    </div>
  );
}
