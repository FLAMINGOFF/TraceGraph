import {CSSProperties,useEffect,useMemo,useState} from 'react'
import {ArrowLeft,ArrowRight,ChevronLeft,ChevronRight,ChevronsLeft,ChevronsRight,Check,Crosshair,Folder,MonitorUp,PanelLeft,PanelRight,Pause,Play,Save,Send,SlidersHorizontal,SplitSquareHorizontal,TimerReset} from 'lucide-react'
import {call} from './bridge'
import {Status,Tools,useRequest} from './Desk'
import {Evidence,EventRow,abbreviated,codeOf,eventTitle,opInfo,time,utc} from './model'
import {Camera,Chronosphere,Projection,color,home,lanes} from './Chronosphere'
import {Chronicle,Frame,Moment,at,reconstruct,frameArgs} from './Chronology'
import {ChronoReports} from './ChronoReports'
import type {Playback} from './Reconstruction'
import {useProjection} from './Projection'
export {Monitor} from './Projection'

type Layout={left:number;right:number;rail:boolean;detail:boolean;compare:boolean;camera:Camera;compact:boolean}
const standard:Layout={left:19,right:23,rail:true,detail:true,compare:false,camera:home,compact:false}
const storage='tg-command-'
function restore(slot:number){
  try{
    const v:Layout=JSON.parse(localStorage.getItem(storage+slot)||'null')
    if(v&&Number.isInteger(v.left)&&v.left>=14&&v.left<=26&&Number.isInteger(v.right)&&v.right>=18&&v.right<=30&&
      [v.rail,v.detail,v.compare,v.compact].every(k=>typeof k==='boolean')&&Number.isFinite(v.camera.yaw)&&
      Number.isFinite(v.camera.pitch)&&Math.abs(v.camera.pitch)<=1.45&&Number.isFinite(v.camera.zoom)&&v.camera.zoom>=.4&&v.camera.zoom<=3)
      return v
  }catch{/* Preferences are optional. */}
  return standard
}

export default function CommandCenter(p:Tools){
  const [book,show]=useState<Chronicle>(),[issue,fail]=useState(''),[offset,page]=useState(0),[generation,retry]=useState(1)
  const {t}=p
  const [receipt,changeReceipt]=useState<number>()
  const jump=(to?:number)=>{show(undefined);changeReceipt(to);page(0)}
  useEffect(()=>{
    let done=false
    show(undefined);fail('')
    reconstruct(p,offset,receipt).then(result=>{if(!done)show(result)}).catch(err=>{if(!done)fail(codeOf(err))})
    return ()=>{done=true}
  },[offset,generation,receipt,p.trace.run_id,p.masked])
  if(!book||!book.times.length)return <div className="commandDesk v6Empty">
    <Status pending={!book&&!issue} error={issue}/>
    {book&&<p>{t('当前窗口没有完整观测','No complete observations in this window')}</p>}
    {receipt&&<button className="outline" onClick={()=>jump()}>{t('回到固定快照','Pinned snapshot')}</button>}
    {offset>0&&<button className="outline" onClick={()=>page(offset-1000)}>{t('上一页','Previous')}</button>}
    {book?.next!=null&&<button className="outline" onClick={()=>page(book.next!)}>{t('下一页','Next')}</button>}
    {(issue||book)&&<button className="outline" onClick={()=>retry(generation+1)}>{t('重试','Retry')}</button>}
  </div>
  return <Desk {...{p,book,offset,page,jump}}/>
}

// Render raw observations immediately. A slower request must never put edges or
// track labels from another frame back onto the current one.
function useSlice(p:Tools,book:Chronicle,index:number,enabled:boolean){
  const [slice,set]=useState<Frame>(),[issue,fail]=useState('')
  const when=book.times[index],latest=index===book.times.length-1
  useEffect(()=>{
    if(!enabled||latest)return
    let done=false
    fail('')
    const timer=window.setTimeout(()=>{
      call('v7',frameArgs(p,book.offset,book.clock.seq??undefined,when))
        .then(data=>{if(!done)set(data)}).catch(error=>{if(!done)fail(codeOf(error))})
    },65)
    return ()=>{done=true;window.clearTimeout(timer)}
  },[book,index,enabled])
  return useMemo(()=>{
    if(latest||!enabled)return book
    if(slice?.at===when)return {...book,links:slice.links,tracks:slice.tracks,alerts:slice.alerts,limited:slice.limited}
    return {...book,links:[],tracks:[],alerts:[],limited:true,failed:[issue||p.t('重算中','Rebuilding')]}
  },[slice,when,issue,book,enabled])

}

function Desk({p,book,offset,page,jump}:{p:Tools;book:Chronicle;offset:number;page:(offset:number)=>void;jump:(seq?:number)=>void}){
  const {t}=p, {times,rows}=book
  const last=times.length-1
  const [index,seek]=useState(last),[baseline,pin]=useState(Math.floor(last*.33)),[playing,play]=useState(false),[speed,rate]=useState(1)
  const [selected,focus]=useState(p.active.id),[lane,filter]=useState(-1)
  const [layout,change]=useState(()=>restore(0)),[settings,toggle]=useState(false)
  const [slot,switchTo]=useState(0),[note,notify]=useState('')
  const {rail,detail,compare,left,right,camera,compact}=layout
  const update=(next:Partial<Layout>)=>{change({...layout,...next});notify('')}
  const save=()=>{
    try{
      const clean={left,right,rail,detail,compare,compact,camera:{yaw:camera.yaw,pitch:camera.pitch,zoom:camera.zoom}}
      localStorage.setItem(storage+slot,JSON.stringify(clean));notify(t('布局已保存','Layout saved'))
    }catch{notify(t('无法保存','Cannot save'))}
  }
  const [reports,showReports]=useState(false)
  const now=useSlice(p,book,index,true),then=useSlice(p,book,baseline,compare)
  const current=useMemo(()=>at(now,index,selected),[now,index,selected])
  const earlier=useMemo(()=>compare?at(then,baseline,''):undefined,[then,compare,baseline])
  const args=frameArgs(p,offset,book.clock.seq??undefined,times[index])
  const inbox=useRequest<{affected:number}>()
  const atHead=index===last&&book.clock.sid===p.refCase.snapshot_id
  useEffect(()=>{
    if(atHead&&!reports&&p.current.role!=='viewer'){
      inbox.clear()
      void inbox.run('v7',{...frameArgs(p,offset,undefined,times[last]),action:'history',peek:true})
    }
  },[book,reports])
  const screen=useProjection(current.scene)
  const goto=(i:number)=>{showReports(false);play(false);focus('');seek(Math.max(0,Math.min(last,i)))}
  const choose=(id:string)=>{play(false);focus(id)}
  const {focused,complete,tracks,signals,groups}=current
  const axis=lanes(t)
  const list=(lane<0?complete:groups[lane]).slice().reverse()
  const [limit,take]=useState(100)
  const exact=useRequest<{machine:Playback}>()
  const exactResult=exact.data?.machine
  const before=Math.min(times[index],times[compare?baseline:0]),after=Math.max(times[index],times[compare?baseline:0])
  const verify=()=>exact.run('v7',{...args,action:'compare',at:after,compare_at:before})
  useEffect(()=>{
    if(!playing)return
    if(index>=last){play(false);return}
    const timer=window.setTimeout(()=>seek(i=>Math.min(i+1,last)),820/speed)
    return ()=>window.clearTimeout(timer)
  },[index,speed,playing,last])
  const togglePlay=()=>{
    showReports(false)
    if(!playing){
      focus('')
      if(index===last)seek(0)
    }
    play(!playing)
  }
  const move=(camera:Camera)=>update({camera})
  const mark=(n:number)=>{filter(lane===n?-1:n);if(!rail)update({rail:true});take(100)}
  const css={'--v6-left':left+'vw','--v6-right':right+'vw'} as CSSProperties
  const scene=(moment:Moment,side:string)=><div className="v6Scene">
    <div className="v6Moment">
      <strong>{side}</strong><code>{utc(times[moment.scene.frame])}</code>
      <span>{moment.scene.nodes.length} {t('节点','nodes')} · {moment.scene.edges.length} {t('边','links')}</span>
    </div>
    <Chronosphere scene={moment.scene} {...{t,camera,move}} names={compact?undefined:moment.visible.map(r=>r.name)} hosts={compact?undefined:book.hosts}
      choose={i=>{if(moment===earlier)seek(moment.scene.frame);choose(moment.visible[i].id)}}
      caption={t('拖动旋转 · 滚轮缩放','Drag to orbit · Scroll to zoom')}/>
    <div className="v6Totals">
      {axis.map((title,i)=>{
        const row=moment.groups[i].at(-1)
        const record=moment.tracks.find(track=>track.last.event_id===row?.id&&[[],['process'],['file'],['permission','session'],['network'],[]][i].includes(track.kind))
        const tip=row?(i===0?book.hosts[row.host]:record?record.label+' · '+record.last.status:row.name):'—'
        return <button key={title} title={tip} aria-pressed={lane===i} onClick={()=>mark(i)}>
          <span><i style={{background:color(i)}}/>{title}<b>{moment.groups[i].length}</b></span>
          <small>{tip}</small>
        </button>
      })}
    </div>
  </div>
  return <div className="commandDesk" style={css} data-testid="command">
    <div className="v6Bar">
      <button className="icon" aria-label={t('实体边栏','Entity panel')} aria-pressed={rail} onClick={()=>update({rail:!rail})}><PanelLeft/></button>
      <button className="icon" aria-label={t('证据边栏','Evidence panel')} aria-pressed={detail} onClick={()=>update({detail:!detail})}><PanelRight/></button>
      <span className="divider"/>
      <strong><Crosshair size={15}/>3D</strong>
      <code>{abbreviated(p.current.case_id,22)}</code>
      <small>{t('帧内重建','Frame links')} · {p.masked?t('已遮盖','Masked'):t('本地显示','Local view')}</small>
      {(now.limited||(compare&&then.limited)||complete.length>420)&&<span className="warning" title={now.failed.join(' · ')}>{t('部分观测','Partial')} {now.failed.join(' / ')}</span>}
      {(book.next!=null||offset>0)&&<div className="v6Pages">
        <button className="icon" disabled={!offset} onClick={()=>page(offset-1000)} aria-label={t('上一页','Previous page')}><ArrowLeft/></button>
        {offset/1000+1}
        <button className="icon" disabled={book.next==null} onClick={()=>page(book.next!)} aria-label={t('下一页','Next page')}><ArrowRight/></button>
      </div>}
      <div className="flex"/>
      <button data-action="command-compare" className="outline" aria-pressed={compare} onClick={()=>update({compare:!compare})}>
        <SplitSquareHorizontal/>{t('对比','Compare')}</button>
      <button data-action="command-monitor" className="outline" aria-pressed={screen.active} onClick={()=>void screen.toggle()}
        title={t('只投放匿名拓扑，不包含原文、编号或时间戳','Anonymous topology only. Omits raw data, IDs and timestamps.')}>
        <MonitorUp/>{screen.active?t('停止投屏','Stop display'):t('独立副屏','Second display')}</button>
      <button data-action="command-layout" className="outline" aria-expanded={settings} onClick={()=>toggle(!settings)}><SlidersHorizontal/>{t('布局','Layout')}</button>
    </div>
    {screen.error&&<span className="warning">{t('副屏不可用','Display unavailable')} · {screen.error}</span>}
    {settings&&<div className="v6Bar v6Layout">
      <label>{t('左栏','Left')} {left}%<input type="range" min="14" max="26" data-action="rail-width" value={left} onChange={e=>update({left:+e.target.value})}/></label>
      <label>{t('右栏','Right')} {right}%<input type="range" min="18" max="30" value={right} onChange={e=>update({right:+e.target.value})}/></label>
      <label><input type="checkbox" checked={compact} onChange={e=>update({compact:e.target.checked})}/>{t('隐藏标签','Hide labels')}</label>
      <div className="flex"/>
      <select aria-label={t('布局槽位','Layout slot')} value={slot} onChange={e=>{switchTo(+e.target.value);notify('')}}>
        {[t('默认布局','Default'),t('布局 2','Layout 2'),t('布局 3','Layout 3')].map((s,i)=><option key={i} value={i}>{s}</option>)}
      </select>
      <button data-action="save-layout" className="outline" onClick={save}><Save/>{t('保存','Save')}</button>
      <button className="outline" onClick={()=>update(restore(slot))}>{t('载入','Load')}</button>
      <button className="outline" onClick={()=>update(standard)}>{t('复位','Reset')}</button>
      <small role="status">{note}</small>
    </div>}
    <div className="v6Main">
      {rail&&<div className="v6Rail">
        <details>
          <summary><Folder size={15}/>{t('案件','Cases')} <span className="count">{p.cases.length}</span></summary>
          {p.cases.map(c=><div className="v6Case" key={c.case_id}>{c.case_id===p.current.case_id&&<Check size={13}/>}{abbreviated(c.case_id,20)} · {c.count}</div>)}
        </details>
        <h3>{t('告警与规则命中','Alerts & matches')}<span className="count">{signals.length+complete.filter(r=>r.lane===5).length}</span></h3>
        <div className="v6Alarms">
          {signals.map((a,i)=><button key={i} onClick={()=>choose(a.event_ids.find(id=>current.byID.has(id))!)}>
            {p.masked?t('规则 ','Rule ')+(i+1):abbreviated(a.title,30)}<small>{a.source}</small></button>)}
          {complete.filter(r=>r.lane===5).map(row=><button key={row.id} onClick={()=>choose(row.id)}>{row.name}</button>)}
          {!groups[5].length&&<p className="muted">{t('截至此帧暂无命中','No matches through this frame')}</p>}
        </div>
        <h3>{t('实体与观测','Entities & events')} <span className="count">{list.length}</span><div className="flex"/>
          <select aria-label={t('筛选轨道','Filter track')} value={lane} onChange={e=>{filter(+e.target.value);take(100)}}>
            <option value="-1">{t('全部','All')}</option>{axis.map((v,i)=><option key={i} value={i}>{v}</option>)}
          </select>
        </h3>
        <div className="v6List">
          {list.slice(0,limit).map((r,i)=>{
            const shown=p.view(r.event),meta=opInfo(shown.op,t)
            return <button key={r.id+i} data-action="command-event" aria-pressed={r.id===focused?.id} onClick={()=>choose(r.id)}>
              <meta.Icon style={{color:color(r.lane)}}/>
              <span><b>{eventTitle(shown)}</b><small>{meta.label} · {book.hosts[r.host]}</small></span><code>{time(r.event.hi).slice(0,8)}</code>
            </button>
          })}
          {list.length>limit&&<button className="outline" onClick={()=>take(limit+100)}>{t('加载更多','More')}</button>}
          {!list.length&&<p className="muted">{t('暂无观测','No observations')}</p>}
        </div>
      </div>}
      <div className="v6Scenes" data-compare={compare}>
        {earlier&&scene(earlier,'A')}
        {scene(current,compare?'B':'UTC')}
      </div>
      {detail&&<div className="v6Rail v6Detail">
        {reports?<ChronoReports key={index} {...{p,book,index,choose}} close={()=>showReports(false)}/>:<>
        {focused&&<EvidencePanel {...{p,playing}} snapshot={book.clock.sid} event={focused.event} key={focused.id}/>}
        <Assistant key={times[index]} {...{p,args,current,choose}}/>
        <div className="v6Tracks">
          <h3>{t('实体变化','Entity changes')} <span className="count">{tracks.length}</span></h3>
          <small>{t('显示已记录变化。版本号只计明确替换。','Recorded changes. Versions count explicit replacements.')}</small>
          {tracks.map(track=><details key={track.id}>
            <summary>{track.uncertain&&'≈ '}{abbreviated(track.label,17)} · {track.last.status}</summary>
            {track.changes.map((change,i)=><button key={i} onClick={()=>choose(change.event_id)}>{time(change.t)} · {change.status}</button>)}
          </details>)}
          <button data-action="command-check" className="outline" disabled={playing||exact.pending} onClick={()=>void verify()}>
            {t('核查两端状态','Check endpoints')}</button>
          <Status {...exact}/>
          {exactResult&&before===exactResult.compare_at&&after===exactResult.at&&<div data-testid="command-state">
            <p>{exactResult.summary}</p>
            {exactResult.limited&&<p className="warning">{t('部分记录','Partial')}</p>}
            <small>{time(before)} → {time(after)}</small>
            {exactResult.tracks.map(track=><p key={track.id}>{track.uncertain&&'≈ '}{track.label} · {track.before} → {track.after}</p>)}
          </div>}
        </div>
        </>}
      </div>}
    </div>
    <div className="v7ChronoClock">
      <span>{t('证据可见时间','Evidence visible')}</span>
      {book.receipts.length?<select aria-label={t('审计发布批次','Audited publication')} data-action="command-clock" value={book.clock.seq??''} onChange={e=>jump(+e.target.value)}>
        {book.receipts.map(r=><option key={r.seq} value={r.seq!}>#{r.seq} · {utc(r.received_us!).slice(0,23)} UTC</option>)}
      </select>:<span>{t('无发布时钟 · 仅固定快照','No receipt · Pinned snapshot only')}</span>}
      <code>{book.clock.sid.slice(0,8)}</code>
      <span>{t('事件截止','Events through')} {utc(times[index]).slice(0,23)}</span>
      <div className="flex"/>
      {p.current.role!=='viewer'&&<button className="outline" data-action="command-revisions" disabled={playing} aria-pressed={reports}
        onClick={()=>{showReports(!reports);update({detail:true})}}>{t('结论复核','Claim review')}
        {atHead&&!reports&&!!inbox.data?.affected&&<span className="warning">{inbox.data.affected}</span>}</button>}
    </div>
    <div className="v6Playback">
      <div className="v6Transport">
        <strong><TimerReset size={16}/>{t('调查时间机','Time machine')}</strong>
        <button className="icon" data-action="command-start" aria-label={t('首帧','First')} disabled={!index} onClick={()=>goto(0)}><ChevronsLeft/></button>
        <button className="icon" data-action="command-prev" aria-label={t('上一帧','Previous frame')} disabled={!index} onClick={()=>goto(index-1)}><ChevronLeft/></button>
        <button className="primary" data-action="command-play" aria-label={playing?t('暂停','Pause'):t('播放','Play')} disabled={!last} onClick={togglePlay}>{playing?<Pause/>:<Play/>}</button>
        <button className="icon" data-action="command-next" aria-label={t('下一帧','Next frame')} disabled={index===last} onClick={()=>goto(index+1)}><ChevronRight/></button>
        <button className="icon" data-action="command-end" aria-label={t('末帧','Last')} disabled={index===last} onClick={()=>goto(last)}><ChevronsRight/></button>
        <select data-action="command-speed" aria-label={t('倍速','Playback speed')} value={speed} onChange={e=>rate(+e.target.value)}>
          {[.25,.5,1,2,4,8].map(s=><option key={s} value={s}>{s}×</option>)}
        </select>
        <span data-testid="command-frame">{index+1} / {times.length}</span>
        <code>{time(times[index])} UTC</code>
        <div className="flex"/>
        <small>{t('等距帧 · 按时间区间上界收录 · 规则命中按观测时间','Even frames · Interval end · Matches by observation time')}</small>
      </div>
      <div className="v6Strip">
        <div className="v6Ticks" aria-hidden>{complete.map((r,i)=><i key={i} style={{
          left:(last?100*r.frame/last:0)+'%',background:color(r.alarm?5:r.lane),opacity:r.frame<=index?1:.32,
          height:r.alarm?'100%':(35+r.lane*10)+'%',
        }}/>)}</div>
        {compare&&<label>A<input aria-label={t('对照帧 A','Reference A')} data-action="command-a" type="range" min={0} max={last} value={baseline} onChange={e=>{play(false);pin(+e.target.value)}}/></label>}
        <label>{compare?'B':'›'}<input aria-label={t('当前帧','Playhead')} data-action="command-slider" type="range" min={0} max={last} value={index} onChange={e=>goto(+e.target.value)}/></label>
      </div>
    </div>
  </div>
}

function EvidencePanel({p,event,playing,snapshot}:{p:Tools;event:EventRow;playing:boolean;snapshot:string}){
  const {t}=p,shown=p.view(event)
  const raw=useRequest<Evidence>()
  const reveal=()=>raw.run('evidence',{...p.refCase,snapshot_id:snapshot,event_id:event.id})
  return <div className="v6Record">
    <h3>{t('证据详情','Evidence')}<span className="count">{abbreviated(shown.origin_id,19)}</span></h3>
    <strong>{eventTitle(shown)}</strong>
    <code>{utc(event.t)} UTC</code>
    <small>{shown.host} · {opInfo(event.op,t).label} · {shown.actor||'—'}</small>
    {event.lo!==event.hi&&<small>{time(event.lo)} – {time(event.hi)}</small>}
    <div className="v6Actions">
      {snapshot===p.refCase.snapshot_id&&<button className="outline" data-action="command-inspect" onClick={()=>p.inspect(event.id)}>{t('定位','Inspect')}</button>}
      {!p.masked&&p.current.role!=='viewer'&&<button className="outline" disabled={playing||raw.pending} data-action="command-raw"
        onClick={()=>raw.data?raw.clear():void reveal()}>{raw.data?t('隐藏原文','Hide raw'):t('查看原文','Show raw')}</button>}
    </div>
    <Status {...raw}/>
    {!p.masked&&raw.data&&!playing&&<div><span className={raw.data.verified?'linked':'warning'}>{raw.data.verified?t('已核验','Verified'):t('未核验','Unverified')}</span>
      <pre data-testid="command-raw">{raw.data.raw}</pre></div>}
  </div>
}
function Assistant({p,args,current,choose}:{p:Tools;args:ReturnType<typeof frameArgs>;current:Moment;choose:(id:string)=>void}){
  const [question,ask]=useState(''),req=useRequest<{answer:string;citations:string[];verified:boolean}>()
  const {t}=p
  return <div className="v6Assistant">
    <h3>{t('调查助手','Assistant')}<span className="badge">{t('本地 · 本页截至此帧','Local · Page to frame')}</span></h3>
    <form onSubmit={e=>{
      e.preventDefault()
      if(question.trim()&&!req.pending)void req.run('v7',{...args,question:question.trim()})
    }}>
      <input value={question} maxLength={1024} autoComplete="off" spellCheck={false} data-action="command-question"
        aria-label={t('调查问题','Investigation question')} placeholder={t('询问证据或缺口','Ask about evidence or gaps')} onChange={e=>{ask(e.target.value);req.clear()}}/>
      <button className="icon" aria-label={t('提问','Ask')} disabled={req.pending||!question.trim()}><Send/></button>
    </form>
    <Status {...req}/>
    {req.data&&<div data-testid="command-answer"><p>{req.data.answer}</p>
      <small>{req.data.verified?t('引文已核对','Citations checked'):t('引文待核','Unverified citations')}</small>
      <div className="references">{req.data.citations.map(k=>current.byID.has(k)&&
        <button className="cite" key={k} onClick={()=>choose(k)}>{current.byID.get(k)!.name}</button>)}</div></div>}
  </div>
}
