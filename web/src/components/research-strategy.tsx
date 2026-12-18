import { patentCitation } from "@/lib/patent-citation";
import type { ReactNode } from "react";
import type { Json } from "@/lib/api";

export default function ResearchStrategy({ item, children }: { item: Json; children?: ReactNode }) {
  const mock = item.basis === "mock" || item.provenance?.kind === "mock";
  const comparisons:Json[]=item.counterexample_search?.results||[];
  const patents=new Map(comparisons.map(row=>[row.application_id,row]));
  return <article className="pc-box wb-brief">
    <div className="pc-between"><small>{item.priority} · {mock?"模拟方案":"研发建议"}</small>
      <span className="pc-chip">原文支持 {mock?0:item.support_count??item.supporting_application_ids?.length??0} 条</span>
    </div>
    <h2>{item.title||item.direction}</h2><p>{item.description}</p>
    {mock&&item.provenance?.label&&<p>{item.provenance.label}</p>}
    {!mock&&<>
      <h3>目标与技术差异</h3>
      <p>{item.goal_fit||"尚未核实与研发目标的匹配程度。"}</p>
      {item.technical_difference&&<p>{item.technical_difference}</p>}
      {item.evidence_gaps?.map((gap:string,i:number)=><p key={i}><strong>待补证　</strong>{gap}</p>)}
      {patents.size ? <details>
        <summary>对照申请 · {patents.size} 件（不计入支持数）</summary>
        <p>{item.counterexample_search.interpretation}</p>
        {Array.from(patents.values()).map((row:Json,index:number)=><blockquote key={row.application_id}>
          <p>{patentCitation(row,(item.evidence?.length||0)+index+1)}</p>
          {comparisons.filter(c=>c.application_id===row.application_id).map((c,i)=><p key={i}>{c.quote}</p>)}
        </blockquote>)}
      </details> : <p>尚无已核实的对照申请。</p>}
    </>}
    <h3>阶段任务与验收条件</h3>
    <ol className="wb-phases">{(item.phases||[]).map((phase:Json,index:number)=><li key={phase.id||index}>
      <span>{String(index+1).padStart(2,"0")}</span><div><h4>{phase.title}</h4>
        {(phase.actions||[]).map((a:Json,i:number)=><p key={a.id||i}>{a.title||String(a)}</p>)}
        {phase.deliverable&&<p><strong>交付物　</strong>{phase.deliverable}</p>}
        {(phase.acceptance||phase.conditions?.length>0)&&<p><strong>验收条件　</strong>{phase.acceptance||phase.conditions.join("、")}</p>}
      </div></li>)}</ol>
    {!item.phases?.length&&(item.actions||[]).map((a:Json,i:number)=><p key={a.id||i}>{a.title||String(a)}</p>)}
    {!!item.conditions?.length&&<details><summary>推进条件</summary>{item.conditions.map((text:string,i:number)=><p key={i}>{text}</p>)}</details>}
    <h3>风险与核查依据</h3>
    {(item.risks||[]).map((r:Json,i:number)=><p key={r.id||i}>{r.title||String(r)}{r.reason&&" · "+r.reason}</p>)}
    {!mock&&item.evidence?.map((e:Json,i:number)=><blockquote key={i}>{e.quote} <p>{patentCitation(e,i+1)}</p></blockquote>)}
    {children}
  </article>;
}
