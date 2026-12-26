import {useRef, useState} from 'react'
import {ChevronRight, Loader2} from 'lucide-react'
import {call} from './bridge'
import {CaseItem, CaseRef, EventRow, Params, Run, Trace, Translate, View, abbreviated, codeOf, eventTitle} from './model'

export type Tools = {
  refCase: CaseRef; current: CaseItem; cases: CaseItem[]; trace: Trace; seed: EventRow; active: EventRow
  openRun: (saved:Run)=>void; query: Params; view: View; masked: boolean; t: Translate; inspect: (id:string)=>void
}

export const pinned = (p:Tools) => ({...p.refCase,run_id:p.trace.run_id})

// Allocate stable, non-identifying labels for references outside the visible query.
export function labels(p: Tools) {
  const byID = new Map([...p.trace.events,...p.trace.context].map(e=>[e.id,e]))
  const lookup = new Map<string, string>()
  return (id: string) => {
    const event = byID.get(id)
    if (event) {
      const row = p.view(event)
      return abbreviated(eventTitle(row),25)+' · '+abbreviated(row.origin_id,14)
    }
    if(!lookup.has(id)) lookup.set(id, 'Δ'+(lookup.size+1))
    return p.masked ? lookup.get(id)! : abbreviated(id,30)
  }
}

export function Metrics({values}:{values:[string,number|string][]}) {
  return <div className="metrics">{values.map(([name,value])=>
    <div key={name}><strong>{value}</strong><small>{name}</small></div>)}</div>
}

export function useRequest<T>() {
  const [data,show]=useState<T>()
  const [error,fail]=useState('')
  const [pending,wait]=useState(false)
  const version=useRef(0)
  const clear=()=>{version.current++;fail('');wait(false);show(undefined)}
  const run=async(method:string,params:Record<string,unknown>={})=>{
    const req=++version.current
    fail('');wait(true)
    try {
      const result = await call(method,params)
      if(req===version.current && !result.cancelled){
        show(result)
        return result as T
      }
    } catch(e) {
      if(req===version.current)fail(codeOf(e))
    } finally {
      if(req===version.current)wait(false)
    }
  }
  return {data,run,error,pending,clear}
}

export function Status({pending,error}:{pending:boolean;error:string}) {
  return pending?<Loader2 className="spin" role="status" size={16}/>:
    error?<p className="warning" role="alert">{error}</p>:null
}

export function Citation({id,p,label}:{id:string;p:Tools;label:(id:string)=>string}) {
  return <button type="button" className="cite" onClick={()=>p.inspect(id)}>{label(id)} <ChevronRight/></button>
}

export function ReferenceList({ids,p,label}:{ids:string[];p:Tools;label:(id:string)=>string}) {
  const [all,toggle]=useState(false)
  return <div className="references">
    {(all?ids:ids.slice(0,6)).map((id,i)=><Citation key={i} {...{id,p,label}}/>)}
    {ids.length>6&&<button type="button" className="cite" onClick={()=>toggle(!all)}>
      {all?p.t('收起','Less'):'+'+(ids.length-6)}</button>}
  </div>
}
