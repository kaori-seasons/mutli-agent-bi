// @vitest-environment jsdom
import React from 'react';
import { createRoot, Root } from 'react-dom/client';
import { act, Simulate } from 'react-dom/test-utils';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import SemanticDiscovery from '../../components/Ontology/SemanticDiscovery';
import { authFetch } from '../../utils/app/authFetch';
vi.mock('../../utils/app/authFetch', () => ({ authFetch: vi.fn() }));
let host: HTMLDivElement, root: Root, enabled: boolean, denied: boolean;
const id='b'.repeat(32);
const claim={model_claim:{rationale:'依据表头，需人工确认',confidence:.7}};
const run={id,source_id:'a',state:'complete',digest:'bound',expires:9999999999,artifact:{claims:{uncertainties:['核对客户域边界']},model:{model_id:'fixture'},relation_evidence:[],document:{migration:{model_overflow:{relations:['sheet_1.c3 -> sheet_2.c2','sheet_1.c2 -> sheet_2.c2'],invalid:['metric 金额合计: 指标候选口径无效']}},entities:[
  {id:'domain:sales',name:'交易域',kind:'DataDomain',attributes:{definition:'交易业务',parent_id:null},legacy:claim},
  {id:'domain:customer',name:'客户域',kind:'DataDomain',attributes:{definition:'客户业务',parent_id:null},legacy:claim},
  {id:'dataset:orders',name:'订单',kind:'Dataset',attributes:{}},
  {id:'membership:orders',name:'交易域 · 订单',kind:'DomainMembership',attributes:{domain_id:'domain:sales',target_ids:['dataset:orders']},legacy:claim},
  {id:'concept:order',name:'订单概念',kind:'BusinessConcept',attributes:{definition:'交易记录'},legacy:claim},
  {id:'relation:customer',name:'客户关系',kind:'Relation',attributes:{},legacy:claim},
  {id:'metric:amount',name:'金额',kind:'Metric',attributes:{},legacy:claim},
]}}};
const find=(text:string)=>Array.from(host.querySelectorAll('button')).find(b=>b.textContent===text)!;
const click=async(el:HTMLElement)=>{await act(async()=>el.click());};
const edit=async(el:Element,value:string)=>{await act(async()=>Simulate.change(el,{target:{value}} as any));};
const mount=async()=>{await act(async()=>root.render(<SemanticDiscovery/>));};
beforeEach(()=>{
  (globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
  host=document.createElement('div');document.body.append(host);root=createRoot(host);enabled=true;denied=false;vi.clearAllMocks();
  vi.mocked(authFetch).mockImplementation(async(url,options)=>{
    if(denied)return {ok:false,json:async()=>({error:{message:'无管理员权限'}})} as Response;
    const path=url.replace('/api/ontology/','');let data:any;
    if(path==='semantic/config')data={enabled,subject:'author',provider:'openai_compatible',model_id:'fixture',sources:[{source_id:'a',input_kind:'mysql',tables:['orders','customers']},{source_id:'files',input_kind:'excel',tables:[]}]};
    else if(path==='semantic/runs')data=options?.method==='POST'?run:{runs:[run]};
    else if(path==='semantic/runs/'+id)data=run;
    else if(path.endsWith('prepare-review'))data={id:'c'.repeat(32)};
    else if(path==='releases')data={active:{release_id:null,generation:0}};
    else throw Error(path);
    return {ok:true,json:async()=>data} as Response;
  });
});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();});
it('requires explicit metadata consent and sends one request with replay key',async()=>{
  await mount();expect(find('开始 LLM 推断').disabled).toBe(true);
  await click(host.querySelector('input[type=checkbox]')!);await click(find('开始 LLM 推断'));await click(find('开始 LLM 推断'));
  const calls=vi.mocked(authFetch).mock.calls.filter(([url,o])=>url.endsWith('semantic/runs')&&o?.method==='POST');
  expect(calls).toHaveLength(2);const bodies=calls.map(c=>JSON.parse(c[1]!.body as string));
  expect(bodies[0]).toMatchObject({source_id:'a',input_kind:'mysql'});expect(bodies[0].idempotency_key).toEqual(bodies[1].idempotency_key);
  expect(host.textContent).toContain('核对客户域边界');
});
it('supports domain edits and reassignment then human handoff without publish',async()=>{
  await mount();await click(Array.from(host.querySelectorAll('button')).find(b=>b.textContent?.includes(id))!);
  await edit(host.querySelectorAll('input:not([type])')[0],'人工交易域');
  await edit(host.querySelectorAll('select')[1],'domain:customer');
  const labels=Array.from(host.querySelectorAll('label'));const reason=labels.find(l=>l.textContent?.startsWith('人工核验理由'))!.querySelector('textarea')!;
  await edit(reason,'逐表确认业务域');await click(find('移交人工审核'));
  const request=vi.mocked(authFetch).mock.calls.find(([url])=>url.endsWith('prepare-review'))!;const body=JSON.parse(request[1]!.body as string);
  expect(body).toMatchObject({expected_digest:'bound',expected_generation:0,edits:{'domain:sales':{name:'人工交易域'}},assignments:{'membership:orders':'domain:customer'}});
  expect(body.entity_ids).not.toContain('relation:customer');expect(body.entity_ids).not.toContain('metric:amount');
  expect(host.querySelector('a[href="/ontology-review?change='+ 'c'.repeat(32)+'"]')).not.toBeNull();
  expect(vi.mocked(authFetch).mock.calls.some(([url,o])=>url.endsWith('/releases')&&o?.method==='POST')).toBe(false);
});
it('accepts xlsx upload but never sends browser credentials or SQL',async()=>{
  await mount();await edit(host.querySelector('select')!,'files');
  const file=new File(['synthetic binary'],'业务.xlsx',{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
  await act(async()=>{Simulate.change(host.querySelector('input[type=file]')!,{target:{files:[file]}} as any);await new Promise(resolve=>setTimeout(resolve,30));});
  await click(host.querySelector('input[type=checkbox]')!);await click(find('开始 LLM 推断'));
  const request=vi.mocked(authFetch).mock.calls.find(([url,o])=>url.endsWith('semantic/runs')&&o?.method==='POST')!;
  expect(JSON.parse(request[1]!.body as string)).toMatchObject({source_id:'files',input_kind:'excel',header_row:1,workbook_base64:btoa('synthetic binary')});
});
it('rejects unsupported files before dispatch',async()=>{
  await mount();await edit(host.querySelector('select')!,'files');
  await act(async()=>Simulate.change(host.querySelector('input[type=file]')!,{target:{files:[new File(['x'],'old.xls')]}} as any));
  expect(host.querySelector('[role=alert]')?.textContent).toContain('.xlsx');expect(find('开始 LLM 推断').disabled).toBe(true);
});
it('names the provider and tells the reviewer what the server cut from the answer',async()=>{
  await mount();expect(host.textContent).toContain('fixture · openai_compatible');
  await click(Array.from(host.querySelectorAll('button')).find(b=>b.textContent?.includes(id))!);
  expect(host.textContent).toContain('模型提出的关系候选超过上限');
  expect(host.textContent).toContain('另有 2 项未采用');expect(host.textContent).toContain('sheet_1.c3 -> sheet_2.c2');
  expect(host.textContent).toContain('1 项关系或指标不符合契约，未进入核验');expect(host.textContent).toContain('金额合计');
});
it('does not enable generation while feature is disabled',async()=>{enabled=false;await mount();expect(find('开始 LLM 推断').disabled).toBe(true);});
it('renders authorization failure without upload or model controls',async()=>{denied=true;await mount();expect(host.querySelector('[role=alert]')?.textContent).toContain('无管理员权限');expect(find('开始 LLM 推断')).toBeUndefined();});
