import {call} from './bridge'
import {Tools,pinned} from './Desk'
import {EventRow,abbreviated,eventTitle,opInfo} from './model'
import {Projection} from './Chronosphere'
import type {Playback} from './Reconstruction'
import type {Queue} from './Operations'

type RecordRow=EventRow & {principal?:string;boundary?:boolean;scope?:string}
type Reading={frame:number;host:number;lane:number;stack:number;id:string;event:RecordRow;alarm:boolean;name:string}
type Timeline={events:RecordRow[];next_offset:number|null}
export type Chronicle={
  times:number[];rows:Reading[];hosts:string[];tracks:Playback['tracks']
  links:Tools['trace']['links'];limited:boolean;alerts:Queue['alerts'];failed:string[];next:number|null
}
const domain=(e:RecordRow)=>{
  if(['alert'].includes(e.op))return 5
  if(['send','receive','flow','bro','dns','packet'].includes(e.op))return 4
  if(['read','replace','partial','file'].includes(e.op))return 2
  if(e.op==='auth'||e.principal)return 3
  if(['create','process'].includes(e.op)||e.actor)return 1
  return 0
}
export async function reconstruct(p:Tools,offset:number):Promise<Chronicle>{
  const {query,t,trace}=p
  const [timeline,machine,queue]=await Promise.allSettled([
    call('timeline',{...p.refCase,limit:1000,offset,start:query.start,end:query.end}) as Promise<Timeline>,
    call('insight',{...pinned(p),section:'machine',masked:p.masked,language:t('zh','en')}) as Promise<{machine:Playback;limited:boolean}>,
    call('operations',{...pinned(p),source:'auto',action:'review',masked:p.masked}) as Promise<Queue>,
  ])
  const failed=[]
  if(timeline.status==='rejected')failed.push(t('时间线','Timeline'))
  if(machine.status==='rejected')failed.push(t('状态','State'))
  if(queue.status==='rejected')failed.push(t('规则','Rules'))
  const page=timeline.status==='fulfilled'?timeline.value:undefined
  const playback=machine.status==='fulfilled'?machine.value:undefined
  const alerts=queue.status==='fulfilled'?queue.value.alerts:[]
  const source:RecordRow[]=page?.events??[...trace.events,...trace.context]
  const events=Array.from(new Map(source.filter(e=>!e.boundary).map(e=>[e.id,e])).values())
  const times=Array.from(new Set(events.map(e=>e.hi))).sort((a,b)=>a-b)
  const index=new Map(times.map((when,i)=>[when,i]))
  const alarms=new Set(alerts.flatMap(a=>a.event_ids))
  const positions=new Map<string,number>(),hostKeys=new Map<string,number>(),hosts:string[]=[]
  const rows=events.sort((a,b)=>a.hi-b.hi||a.id.localeCompare(b.id)).map(event=>{
    const shown=p.view(event)
    const key=JSON.stringify([event.kind,event.scope,event.host])
    if(!hostKeys.has(key)){
      hostKeys.set(key,hosts.length)
      hosts.push(abbreviated(shown.host,17))
    }
    const host=hostKeys.get(key)!,frame=index.get(event.hi)!,lane=domain(event)
    const cell=[host,frame,lane].join('.'),stack=positions.get(cell)||0
    positions.set(cell,stack+1)
    const name=opInfo(event.op,t).label+' · '+abbreviated(eventTitle(shown),17)
    return {frame,host,lane,stack,event,name,id:event.id,alarm:lane===5||alarms.has(event.id)}
  })
  const limited=offset>0||!!page?.next_offset||!!playback?.limited||!!playback?.machine.limited||
    trace.truncated||events.length<source.length||!!failed.length
  return {times,hosts,rows,links:trace.links,tracks:playback?.machine.tracks??[],alerts,limited,failed,next:page?.next_offset??null}
}

const categories=['actor','version','network','create']
export function at(book:Chronicle,frame:number,selected:string){
  const complete=book.rows.filter(r=>r.frame<=frame)
  const byID=new Map(complete.map(row=>[row.id,row]))
  const focused=byID.get(selected)??complete.at(-1)
  const visible=complete.slice(-420)
  if(focused&&!visible.includes(focused))visible[0]=focused
  const lookup=new Map(visible.map((row,i)=>[row.id,i]))
  const edges:Projection['edges']=[]
  for(const [src,dst,kind] of book.links){
    const i=lookup.get(src),j=lookup.get(dst)
    if(i===undefined||j===undefined)continue
    const k=categories.indexOf(kind)
    edges.push([i,j,k<0?4:k])
  }
  const scene:Projection={
    nodes:visible.map(row=>[row.frame,row.host,row.lane,row.stack]),edges,
    frame,frames:book.times.length,hosts:book.hosts.length,selected:lookup.get(focused?.id??'')??-1,
  }
  const tracks=book.tracks.flatMap(track=>{
    const changes=track.changes.filter(e=>byID.has(e.event_id))
    const last=changes.at(-1)
    if(!last)return []
    return [{...track,changes,last}]
  }).sort((a,b)=>b.last.t-a.last.t)
  const hostRows=Array.from(new Map(complete.map(row=>[row.host,row])).values())
  const kinds=[['process'],['file'],['session','permission'],['network']]
  const groups=[hostRows,...kinds.map((ks,i)=>{
    const trackRows=tracks.filter(track=>ks.includes(track.kind)).map(track=>byID.get(track.last.event_id)!)
    const seen=new Set(tracks.flatMap(track=>ks.includes(track.kind)?track.changes.map(e=>e.event_id):[]))
    const extra=complete.filter(row=>row.lane===i+1&&!seen.has(row.id))
    return [...trackRows,...extra].sort((a,b)=>a.frame-b.frame)
  }),complete.filter(row=>row.alarm)]
  const signals=book.alerts.filter(alert=>alert.event_ids.some(id=>byID.has(id)))
  return {scene,focused,visible,complete,byID,signals,tracks,groups}
}
export type Moment=ReturnType<typeof at>
