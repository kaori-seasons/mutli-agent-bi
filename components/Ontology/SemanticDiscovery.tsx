import React, { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { authFetch } from '../../utils/app/authFetch';

type Entity = { id: string; kind: string; name: string; availability: string; attributes: Record<string, any>; legacy?: { model_claim?: { rationale: string; confidence: number } } };
type Run = { id: string; source_id: string; state: string; error_code?: string; digest: string; expires: number; artifact?: {
  document: { entities: Entity[]; migration?: { model_overflow?: Record<string, string[]> } }; claims: { uncertainties: string[] }; model: { model_id: string; input_tokens?: number; output_tokens?: number }; relation_evidence: unknown;
} };
type Config = { enabled: boolean; subject: string; provider?: string | null; model_id: string; sources: { source_id: string; input_kind: 'mysql' | 'excel'; tables: string[] }[] };
const button = 'rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-900 hover:bg-slate-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-indigo-600 disabled:opacity-40 disabled:cursor-not-allowed';
const field = 'mt-2 w-full rounded-lg border border-slate-300 bg-white p-3 text-sm text-slate-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-indigo-600';
const card = 'min-w-0 rounded-xl border border-slate-200 bg-white p-5 shadow-sm';
const names: Record<string, string> = { running: '正在推断', complete: '候选待核验', failed: '推断失败', DataDomain: '业务域', DomainMembership: '表的主域归属', BusinessConcept: '业务概念', Mapping: '字段映射', Metric: '指标候选', Relation: '关系候选' };
// What the server cut or dropped from a model answer, in words a reviewer can act on.
const lists: Record<string, string> = { domains: '业务域', concepts: '业务概念', relations: '关系候选', metrics: '指标候选', uncertainties: '待确认问题' };
function overflowNotes(overflow: Record<string, string[]> = {}): string[] {
  return Object.entries(overflow).map(([kind, items]) => {
    const shown = items.slice(0, 3).join('；') + (items.length > 3 ? ' …' : '');
    if (kind === 'invalid') return `${items.length} 项关系或指标不符合契约，未进入核验：${shown}。`;
    if (kind === 'duplicates') return `${items.length} 项重复候选只保留了一个。`;
    return `模型提出的${lists[kind] || kind}超过上限：只保留前若干项进入核验，另有 ${items.length} 项未采用（${shown}）。`;
  });
}
async function api(path: string, data?: unknown) {
  const response = await authFetch('/api/ontology/' + path, data === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error?.message || '请求未完成，请刷新作业列表核对状态');
  return result;
}

export default function SemanticDiscovery({ onSignOut }: { onSignOut?: () => void } = {}) {
  const [config, setConfig] = useState<Config>();
  const [source, setSource] = useState('');
  const [context, setContext] = useState('');
  const [encoded, setEncoded] = useState('');
  const [fileName, setFileName] = useState('');
  const [headerRow, setHeaderRow] = useState(1);
  const [consent, setConsent] = useState(false);
  const [runs, setRuns] = useState<Run[]>([]);
  const [run, setRun] = useState<Run>();
  const [selected, setSelected] = useState<string[]>([]);
  const [edits, setEdits] = useState<Record<string, any>>({});
  const [assignments, setAssignments] = useState<Record<string, string>>({});
  const [advanced, setAdvanced] = useState('{}');
  const [reason, setReason] = useState('');
  const [active, setActive] = useState({ release_id: null as string | null, generation: 0 });
  const [changeId, setChangeId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const lastRequest = useRef<{ fingerprint: string; key: string }>();
  const option = config?.sources.find(s => s.source_id === source);
  async function action(work: () => Promise<void>) {
    setBusy(true); setError('');
    try { await work(); } catch (e) { setError(e instanceof Error ? e.message : '操作失败'); } finally { setBusy(false); }
  }
  async function refresh() {
    const [r, h] = await Promise.all([api('semantic/runs'), api('releases')]); setRuns(r.runs); setActive(h.active);
  }
  function choose(value: Run) {
    setRun(value); setSelected(value.artifact?.document.entities.filter(e => ['DataDomain', 'DomainMembership', 'BusinessConcept', 'Mapping'].includes(e.kind)).map(e => e.id) || []);
    setEdits({}); setAssignments({}); setAdvanced('{}'); setReason(''); setChangeId('');
  }
  useEffect(() => { void action(async () => {
    const value: Config = await api('semantic/config'); setConfig(value); setSource(value.sources[0]?.source_id || ''); await refresh();
  }); }, []);
  async function file(file?: File) {
    setEncoded(''); setFileName('');
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.xlsx') || file.size > 2 * 1024 * 1024) throw new Error('请选择 2 MiB 内的 .xlsx 文件。旧版 .xls 请另存为 .xlsx。');
    const data = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(',')[1]); reader.onerror = () => reject(new Error('读取文件失败')); reader.readAsDataURL(file);
    });
    setEncoded(data); setFileName(file.name);
  }
  const entities = run?.artifact?.document.entities || [];
  const domains = entities.filter(e => e.kind === 'DataDomain');
  return <main className="min-h-screen bg-slate-50 text-slate-900"><div className="mx-auto max-w-7xl space-y-6 px-4 py-8 sm:px-8">
    <header className="flex flex-wrap items-start justify-between gap-4"><div><p className="text-sm font-medium text-indigo-700">数据治理 / 语义发现</p>
      <h1 className="mt-1 text-3xl font-semibold">从数据发现业务本体</h1><p className="mt-3 max-w-3xl text-sm text-slate-600">选择数据库或上传 Excel，由模型提出业务域、概念、关系和指标。核对与修订后，再交给另一位管理员审核；生成结果不会自动发布。</p></div>
      <nav aria-label="本体导航" className="flex flex-wrap gap-2"><Link className={button} href="/ontology-review">候选与审核</Link><Link className={button} href="/">返回分析</Link>{onSignOut && <button className={button} onClick={onSignOut}>退出登录</button>}</nav></header>
    <div className="rounded-lg border border-indigo-200 bg-indigo-50 p-4 text-sm">自动推断 → 候选预览 → 人工修订 → 独立审核。查询灰度不因本次推断而开启。</div>
    <div role="status" aria-live="polite">{busy ? '正在处理，请勿重复提交。模型推断可能需要几十秒…' : changeId ? '已移交待审核，尚未发布。' : ''}</div>
    {error && <p role="alert" className="rounded-lg border border-red-300 bg-red-50 p-4 text-red-900">{error}</p>}
    {config && <div className="grid items-start gap-6 lg:grid-cols-3">
      <section className={card + ' space-y-4'} aria-labelledby="input-title"><h2 id="input-title" className="text-xl font-semibold">1. 提供数据</h2>
        {!config.enabled && <p>语义推断尚未启用。请配置模型和允许发送目录的数据源；不需要开启查询灰度。</p>}
        <label className="block text-sm">已授权的数据源<select className={field} value={source} disabled={busy} onChange={e => { setSource(e.target.value); setConsent(false); }}>
          <option value="">请选择</option>{config.sources.map(s => <option key={s.source_id} value={s.source_id}>{s.input_kind === 'excel' ? 'Excel' : 'MySQL'} · {s.source_id}</option>)}</select></label>
        {option?.input_kind === 'mysql' && <p className="text-sm text-slate-600">联合分析：{option.tables.join('、')}。连接与表列权限由管理员配置，不在页面提交数据库密码。</p>}
        {option?.input_kind === 'excel' && <><label className="block text-sm">Excel 工作簿<input className={field} type="file" accept=".xlsx" disabled={busy} onChange={e => void action(() => file(e.target.files?.[0]))} /></label>
          <p className="text-xs text-slate-600">{fileName || '每表一行唯一列名；支持中文表头和多个工作表。请移除隐藏表并将公式转换为值。'}</p>
          <label className="block text-sm">表头行<input className={field} type="number" min={1} max={20} value={headerRow} disabled={busy} onChange={e => setHeaderRow(Number(e.target.value))} /></label></>}
        <label className="block text-sm">业务背景（可选）<textarea className={field} rows={4} maxLength={4000} value={context} disabled={busy} placeholder="例如：这是零售订单与客户数据。请区分交易域和客户域。不要填写密钥或个人信息。" onChange={e => setContext(e.target.value)} /></label>
        <label className="flex items-start gap-2 text-sm"><input className="mt-1" type="checkbox" checked={consent} disabled={busy} onChange={e => setConsent(e.target.checked)} /><span>确认将表/列名称、注释、业务背景和受限统计发送到配置的模型；不发送原始业务行。</span></label>
        <p className="break-all text-xs text-slate-500">模型：{config.model_id || '未启用'}{config.provider ? ` · ${config.provider}` : ''}</p>
        <button className={button + ' border-indigo-400'} disabled={busy || !config.enabled || !option || !consent || (option.input_kind === 'excel' && !encoded)} onClick={() => void action(async () => {
          if (!option) return;
          const payload = { source_id: source, input_kind: option.input_kind, business_context: context, ...(option.input_kind === 'excel' ? { workbook_base64: encoded, header_row: headerRow } : {}) };
          const fingerprint = JSON.stringify(payload);
          if (lastRequest.current?.fingerprint !== fingerprint) lastRequest.current = { fingerprint, key: crypto.randomUUID() };
          const result = await api('semantic/runs', { ...payload, idempotency_key: lastRequest.current!.key }); choose(result); await refresh();
        })}>开始 LLM 推断</button>
        <button className={button + ' ml-2'} disabled={busy} onClick={() => void action(refresh)}>刷新作业</button>
        {run && run.state !== 'running' && <button className={button} disabled={busy} onClick={() => { lastRequest.current = undefined; setRun(undefined); setChangeId(''); }}>新建同范围推断</button>}
        <ul aria-label="语义推断作业" className="space-y-2">{runs.map(r => <li key={r.id}><button className={button + ' w-full text-left'} disabled={busy} onClick={() => void action(async () => choose(await api('semantic/runs/' + r.id)))}>{r.source_id} · {names[r.state] || r.state}<span className="block break-all font-mono text-xs">{r.id}</span></button></li>)}</ul>
      </section>
      <section className={card + ' space-y-5 lg:col-span-2'} aria-labelledby="preview-title"><h2 id="preview-title" className="text-xl font-semibold">2. 核对业务域与候选</h2>
        {!run ? <p className="text-slate-600">推断完成后，在这里查看主域划分、概念定义和验证依据。</p> : <><p>{names[run.state] || run.state} {run.error_code || ''}</p>
          {run.artifact && <><p className="text-sm text-slate-600">以下置信度是模型自评，不是正确率。候选证据有效至 {new Date(run.expires * 1000).toLocaleString()}。</p>
            {run.artifact.claims.uncertainties.length > 0 && <div className="rounded-lg border border-amber-200 bg-amber-50 p-4"><h3 className="font-medium">待确认问题</h3><ul className="mt-2 list-disc space-y-1 pl-5 text-sm">{run.artifact.claims.uncertainties.map((u, i) => <li key={i}>{u}</li>)}</ul></div>}
            {overflowNotes(run.artifact.document.migration?.model_overflow).map((note, i) => <p key={i} className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{note}</p>)}
            <div className="grid gap-3 sm:grid-cols-2">{domains.map(d => <article key={d.id} className="min-w-0 rounded-lg border border-indigo-200 p-4"><label className="text-sm font-medium">业务域名称<input className={field} value={edits[d.id]?.name ?? d.name} disabled={busy} onChange={e => setEdits({ ...edits, [d.id]: { ...edits[d.id], name: e.target.value } })} /></label>
              <label className="mt-3 block text-sm">业务边界<textarea className={field} rows={3} value={edits[d.id]?.attributes?.definition ?? d.attributes.definition} disabled={busy} onChange={e => setEdits({ ...edits, [d.id]: { ...edits[d.id], attributes: { ...d.attributes, definition: e.target.value } } })} /></label>
              <p className="mt-2 text-xs text-slate-600">{d.attributes.parent_id ? `父域：${entities.find(e => e.id === d.attributes.parent_id)?.name}` : '顶层域'} · 模型自评 {d.legacy?.model_claim?.confidence}</p><p className="mt-2 break-words text-sm">{d.legacy?.model_claim?.rationale}</p></article>)}</div>
            <fieldset disabled={busy} className="space-y-3"><legend className="font-medium">调整表的主域归属</legend>{entities.filter(e => e.kind === 'DomainMembership').map(m => <label key={m.id} className="block text-sm">{entities.find(e => e.id === m.attributes.target_ids[0])?.name}<select className={field} value={assignments[m.id] || m.attributes.domain_id} onChange={e => setAssignments({ ...assignments, [m.id]: e.target.value })}>{domains.map(d => <option key={d.id} value={d.id}>{edits[d.id]?.name || d.name}</option>)}</select></label>)}</fieldset>
            <fieldset disabled={busy || run.state !== 'complete'} className="max-h-80 space-y-3 overflow-auto rounded-lg border p-3"><legend className="px-1 font-medium">选择移交实体（依赖自动补齐）</legend>{entities.filter(e => names[e.kind]).map(e => <label key={e.id} className="flex items-start gap-2 text-sm"><input className="mt-1" type="checkbox" checked={selected.includes(e.id)} onChange={event => setSelected(event.target.checked ? [...selected, e.id] : selected.filter(k => k !== e.id))} /><span>{e.name} · {names[e.kind]} · 候选<span className="block break-words text-xs text-slate-500">{e.legacy?.model_claim?.rationale}</span></span></label>)}</fieldset>
            <p className="text-xs text-slate-600">关系和指标默认不勾选。关系需通过数据验证并人工确认连接方向；指标需确认粒度、单位与时间。没有生成可执行 MetricContract。</p>
            <details><summary className="cursor-pointer font-medium">完整定义、映射与关系证据</summary><pre className="mt-2 max-h-96 overflow-auto whitespace-pre-wrap break-all rounded bg-slate-100 p-3 text-xs">{JSON.stringify({ document: run.artifact.document, relations: run.artifact.relation_evidence }, null, 2)}</pre></details>
            <details><summary className="cursor-pointer font-medium">高级人工修订</summary><label className="block text-sm">实体 ID → 修订字段 JSON<textarea className={field + ' font-mono text-xs'} rows={6} value={advanced} disabled={busy} onChange={e => setAdvanced(e.target.value)} /></label></details>
            <label className="block text-sm">人工核验理由<textarea className={field} rows={3} maxLength={2000} value={reason} disabled={busy} onChange={e => setReason(e.target.value)} /></label>
            <button className={button + ' border-indigo-400'} disabled={busy || run.state !== 'complete' || !selected.length || !reason.trim()} onClick={() => void action(async () => {
              const allEdits = { ...edits, ...JSON.parse(advanced) };
              const result = await api(`semantic/runs/${run.id}/prepare-review`, { expected_digest: run.digest, entity_ids: selected,
                edits: Object.fromEntries(Object.entries(allEdits).filter(([k]) => selected.includes(k))), assignments: Object.fromEntries(Object.entries(assignments).filter(([k]) => selected.includes(k))),
                reason, expected_active: active.release_id, expected_generation: active.generation });
              setChangeId(result.id); await refresh();
            })}>移交人工审核</button>
            {changeId && <Link className={button + ' ml-2 inline-block'} href={'/ontology-review?change=' + changeId}>打开独立审核</Link>}
          </>}
        </>}
      </section>
    </div>}
  </div></main>;
}
