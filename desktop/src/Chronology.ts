import {call} from './bridge'
import {Tools,pinned} from './Desk'
import {EventRow,abbreviated,eventTitle,opInfo} from './model'
import {Projection} from './Chronosphere'
import type {Playback} from './Reconstruction'


type RecordRow=EventRow & {principal?:string;boundary?:boolean;scope?:string}
type Reading={frame:number;host:number;lane:number;stack:number;id:string;event:RecordRow;alarm:boolean;name:string}
export type Receipt={sid:string;received_us:number|null;seq:number|null}
export type Alert={title:string;source:string;event_ids:string[]}
export type Frame={events:RecordRow[];next_offset:number|null;links:Tools['trace']['links'];at:number
  alerts:Alert[];tracks:Playback['tracks'];limited:boolean;receipts:Receipt[];clock:Receipt;receipts_limited:boolean;projected:boolean}
export type Chronicle={
  times:number[];rows:Reading[];hosts:string[];tracks:Playback['tracks']
  links:Tools['trace']['links'];limited:boolean;alerts:Alert[];failed:string[];next:number|null
  receipts:Receipt[];clock:Receipt;offset:number
}
const domain=(e:RecordRow)=>{
  if(['alert'].includes(e.op))return 5
  if(['send','receive','flow','bro','dns','packet'].includes(e.op))return 4
  if(['read','replace','partial','file'].includes(e.op))return 2
  if(e.op==='auth'||e.principal)return 3
  if(['create','process'].includes(e.op)||e.actor)return 1
  return 0
}
export const frameArgs=(p:Tools,offset:number,receipt?:number,at?:number)=>({
  ...pinned(p),section:'time',action:'frame',masked:p.masked,language:p.t('zh','en'),offset,receipt,at
})
export async function reconstruct(p:Tools,offset:number,receipt?:number):Promise<Chronicle>{
  const {t}=p
  const page:Frame=await call('v7',frameArgs(p,offset,receipt))
  const failed=[]
  if(!page.projected)failed.push(t('请缩小时间窗','Reduce window'))
  if(page.receipts_limited)failed.push(t('仅列最近 256 次发布','Last 256 publications'))
  const {alerts,events}=page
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
  return {times,hosts,rows,links:page.links,tracks:page.tracks,alerts,limited:page.limited,failed,next:page.next_offset,
    receipts:page.receipts,clock:page.clock,offset}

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
    frame,frames:frame+1,hosts:Math.max(...complete.map(r=>r.host))+1,selected:lookup.get(focused?.id??'')??-1,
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
