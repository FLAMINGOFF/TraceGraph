import { useEffect, useMemo, useRef, useState } from 'react'
import { Circle, Clock3, Crosshair, Focus, FolderOpen, Minus, Orbit, Play, Plus, Save, Square } from 'lucide-react'
import { call } from './bridge'
import { EventRow, Trace, Translate, View, abbreviated, codeOf, eventTitle, opInfo, relation } from './model'

type Camera = { yaw:number; pitch:number; scale:number; focus:number; dx:number; dy:number }
type Frame = [number,number,number,number,number,number,number,number,number]
type Tape = { version:1|2; run:string; frames:Frame[] }
type Vector = [number, number, number]
type Projection = { x:number; y:number; depth:number; scale:number }
type Props = {
  view:View; t:Translate; trace:Trace; events:EventRow[]; active?:string; seed:string
  select:(event:EventRow)=>void; restart:(event:EventRow)=>void
  path:string[]; play:(on:boolean)=>void; cursor:number|null; step:(index:number|null)=>void
  playing:boolean; onStep:(event:EventRow)=>void; expand:()=>void
  tape?:Tape; keep:(tape:Tape)=>void; locked:boolean
}

const initial:Camera = { yaw:-.38,pitch:.73,scale:1,focus:-1,dx:0,dy:0 }
const clamp = (low:number, n:number, high:number) => Math.min(high,Math.max(low,n))
const colors = ['var(--accent)','var(--blue)','var(--purple)','var(--orange)']
const finite = (value:number) => Number.isFinite(value) && Math.abs(value)<=300000

// Layout in world coordinates. Each machine is a separate grid of observations.
// Time advances both along a row and upwards. The camera orbits the focus point.
function space(events:EventRow[], temporal:boolean) {
  const first=events[0]?.t??0,last=events.at(-1)?.t??first
  const lift=temporal?clamp(6,Math.sqrt(events.length)*1.8,15):2.6
  const hosts = new Map<string,number[]>()
  events.forEach((e,i) => {
    if (!hosts.has(e.host)) hosts.set(e.host, [])
    hosts.get(e.host)!.push(i)
  })
  const across = Math.ceil(Math.sqrt(hosts.size))
  const lanes = Math.min(10,Math.ceil(Math.sqrt(Math.max(...[...hosts.values()].map(h=>h.length)))))
  const depth = Math.max(2,Math.ceil(Math.max(...[...hosts.values()].map(h=>h.length))/lanes))
  const width = Math.max(2,lanes)*2.25
  const length = depth*2.1
  const nodes:Vector[] = []
  const floors = [...hosts.values()].map((host,i) => {
    const rowSize=Math.min(across,hosts.size-Math.floor(i/across)*across)
    const x = ((i%across)-(rowSize-1)/2)*(width+1.25)
    const z = (Math.floor(i/across)-(Math.ceil(hosts.size/across)-1)/2)*(length+1.5)
    const cols = Math.min(lanes,Math.ceil(Math.sqrt(host.length)))
    const rows = Math.ceil(host.length/cols)
    host.forEach((id,j) => {
      const row = Math.floor(j/cols)
      const order = row%2 ? cols-1-(j%cols) : j%cols
      const progress=temporal?(events[id].t-first)/Math.max(1,last-first):id/Math.max(1,events.length-1)
      nodes[id] = [x+(order-(cols-1)/2)*2.25, .58+lift*progress, z-(row-(rows-1)/2)*2.1]
    })
    return {x,z,host,color:colors[i%colors.length]}
  })
  return {nodes,floors,width,length,lift,temporal,duration:last-first,spanX:across*(width+1.25),spanZ:Math.ceil(hosts.size/across)*(length+1.5)}
}

function project(camera:Camera, grid:ReturnType<typeof space>, width:number, height:number) {
  const {yaw,pitch,dx,dy}=camera
  const [cx,cy,cz]=grid.nodes[camera.focus] ?? [0,grid.temporal?.58+grid.lift/2:1.06,0]
  const c=Math.cos(yaw), s=Math.sin(yaw), cp=Math.cos(pitch), sp=Math.sin(pitch)
  const radius = Math.hypot(grid.spanX,grid.spanZ,grid.temporal?grid.lift:4)
  const distance = radius*1.75
  const zoom = 1.39*camera.scale*Math.min(width/(grid.spanX+.5*grid.spanZ),height/(grid.spanZ+.45*grid.spanX+(grid.temporal?grid.lift+1:3.6)))
  return ([x,y,z]:Vector):Projection=>{
    const horizontal = c*(x-cx)-s*(z-cz)
    const far = s*(x-cx)+c*(z-cz)
    const depth = sp*(y-cy)+cp*far
    const scale = zoom*distance/Math.max(1,distance-depth)
    return {x:width*(.5+dx)+horizontal*scale,y:height*(.46+dy)+(sp*far-cp*(y-cy))*scale,depth,scale}
  }
}

// A recording contains elapsed times, camera values and event ordinals only.
// It cannot load data into another query, change the graph, or hide privacy controls.
function validate(tape:Tape, run:string, n:number) {
  if (!tape || ![1,2].includes(tape.version) || tape.run!==run) throw Error('REPLAY_RUN_MISMATCH')
  if (!Array.isArray(tape.frames) || !tape.frames.length || tape.frames.length>6000) throw Error('INVALID_REPLAY')
  let at=0
  for (const [i,f] of tape.frames.entries()) {
    if (!Array.isArray(f) || f.length!==9 || !f.every(finite) || !Number.isInteger(f[0])
        || (i===0 && f[0]!==0) || f[0]<at || f[2]<.09 || f[2]>1.52 || f[3]<.22 || f[3]>8
        || !f.slice(4,7).every(k=>Number.isInteger(k) && k>=-1 && k<n)
        || Math.abs(f[7])>5 || Math.abs(f[8])>5) throw Error('INVALID_REPLAY')
    at=f[0]
  }
  return tape
}

export default function OrbitGraph(p:Props) {
  const { t, trace, view, events, active, seed, select, restart, cursor, step, play, onStep, tape, keep }=p
  const [cam,move] = useState(initial)
  const [size,resize] = useState([640,520])
  const [hover,over] = useState<number>()
  const [recording,record] = useState(false)
  const [review,replay] = useState(false)
  const [elapsed,tick] = useState(0)
  const [error,fail] = useState('')
  const [saved,savedAs] = useState(false)
  const surface=useRef<HTMLDivElement>(null)
  const grab=useRef<{x:number;y:number;cam:Camera;slide:boolean}>()
  const sample=useRef<Frame>()
  const start=useRef(0)
  const frames=useRef<Frame[]>([])
  const [temporal,timeAxis]=useState(false)
  const grid = useMemo(()=>space(events,temporal),[events,temporal])
  const fit=(timed:boolean)=>move(timed?{...initial,pitch:.36}:initial)
  const [w,h] = size
  const ids = useMemo(()=>new Map(events.map((e,i)=>[e.id,i])),[events])
  const selected=active ? ids.get(active)??-1 : -1
  const look = project(cam,grid,w,h)
  const visible = new Set(p.path.length?p.path:events.slice(0,(cursor??events.length)+1).map(e=>e.id))
  const projections = grid.nodes.map(look)
  const dense=events.length>24 && cam.scale<1.75
  const ordered=projections.map((node,i)=>({...node,i})).sort((a,b)=>a.depth-b.depth)
  const priority=[...ordered].sort((a,b)=>Number(b.i===selected)-Number(a.i===selected) || Number(b.i===hover)-Number(a.i===hover) || b.depth-a.depth)
  const labels:Projection[]=[]
  const shown=new Set<number>(), above=new Set<number>()
  for (const pos of priority) {
    if (pos.x<0 || pos.x>w || pos.y<0 || pos.y>h || !visible.has(events[pos.i].id)) continue
    const important = pos.i===selected || pos.i===hover
    if (dense&&!important) continue
    const offset = clamp(6,pos.scale*.275,22)+17
    const free = (y:number) => y>16 && y<h-16 &&
      !labels.some(l=>Math.abs(l.x-pos.x)<104 && Math.abs(l.y-y)<24) &&
      !ordered.some(n=>n.i!==pos.i && Math.abs(n.x-pos.x)<62 && Math.abs(n.y-y)<28)
    const down=free(pos.y+offset)
    if(!down && free(pos.y-offset)) above.add(pos.i)
    else if(!down&&!important) continue
    labels.push({...pos,y:above.has(pos.i)?pos.y-offset:pos.y+offset});shown.add(pos.i)
  }
  useEffect(()=>{
    const observer=new ResizeObserver(([entry])=>resize([entry.contentRect.width,entry.contentRect.height]))
    observer.observe(surface.current!)
    return ()=>observer.disconnect()
  },[])
  const round=(v:number)=>Math.round(v*10000)/10000
  sample.current = [0,round(cam.yaw),round(cam.pitch),round(cam.scale),cam.focus,cursor??-1,selected,round(cam.dx),round(cam.dy)]
  const stop = () => {
    if (!frames.current.length) return
    const last=frames.current.at(-1)!
    const end=Math.min(300000,Math.round(performance.now()-start.current))
    if (frames.current.length<6000) frames.current.push([Math.max(end,last[0]),...sample.current!.slice(1)] as Frame)
    keep({version:temporal?2:1, run:trace.run_id, frames:[...frames.current]})
    record(false)
  }
  useEffect(()=>{
    if (!recording) return
    const id=window.setInterval(()=>{
      const elapsed=Math.round(performance.now()-start.current)
      if (elapsed>=300000 || frames.current.length>=5999) {stop();return}
      const f=sample.current!
      const last=frames.current.at(-1)!
      if (f.some((v,i)=>i>0 && v!==last[i])) frames.current.push([elapsed,...f.slice(1)] as Frame)
      tick(elapsed)
    },60)
    return ()=>clearInterval(id)
  },[recording])
  useEffect(()=>{
    if (!review || !tape) return
    const at=performance.now()
    let id=0, index=0
    const next = () => {
      const elapsed=Math.round(performance.now()-at)
      while(index<tape.frames.length && tape.frames[index][0]<=elapsed) {
        const [,yaw,pitch,scale,focus,cursor,selected,dx,dy] = tape.frames[index++]
        move({yaw,pitch,scale,focus,dx,dy})
        step(cursor===-1 ? null : cursor)
        if (selected!==-1) onStep(events[selected])
      }
      tick(elapsed)
      if(index<tape.frames.length) id=requestAnimationFrame(next)
      else replay(false)
    }
    next()
    return ()=>cancelAnimationFrame(id)
  },[review,tape,events,onStep,step])
  useEffect(()=>{if(p.playing || p.path.length) replay(false)},[p.playing,p.path])
  const zoom=(ratio:number)=>move(c=>({...c,scale:clamp(.22,c.scale*ratio,8)}))
  const pivot=(i:number)=>move(c=>({...c,dx:0,dy:0,focus:i,scale:Math.max(1.45,c.scale)}))
  const save=async()=>{
    try {
      fail('')
      const data=await call('save_replay',{model:tape})
      if(data.ok)savedAs(true)
    } catch(e){fail(codeOf(e))}
  }
  const open=async()=>{
    fail('');play(false)
    try {
      const data=await call('open_replay')
      if(data.cancelled)return
      const loaded=validate(data.model,trace.run_id,events.length)
      keep(loaded)
      timeAxis(loaded.version===2)
      savedAs(false)
      replay(true)
    } catch(e){fail(codeOf(e))}
  }
  const point=([x,y,z]:Vector)=>{const a=look([x,y,z]);return a.x+','+a.y}
  const x0=-grid.spanX*.46,z0=grid.spanZ*.36
  const plane=grid.nodes[cursor??selected]?.[1]
  const axisLabel=(us:number)=>{
    const [denom,unit]=grid.duration>=3600e6?[3600e6,'h']:grid.duration>=60e6?[60e6,'min']:grid.duration>=1e6?[1e6,'s']:grid.duration>=1e3?[1e3,'ms']:[1,'µs']
    return '+'+Number((us/Number(denom)).toFixed(2))+' '+unit
  }
  const sizes=ordered.map(o=>[o.i,clamp(6,o.scale*.275,22)] as const)
  const radii=new Map(sizes)
  return <>
    <div ref={surface} className="canvas orbit" tabIndex={0} data-yaw={round(cam.yaw)}
      aria-label={t('三维主机图，方向键旋转，正负键缩放，Home 复位','3D map. Arrow keys rotate, plus and minus zoom, Home resets.')}
      onKeyDown={e=>{
        if(review || e.target!==e.currentTarget)return
        if(e.key==='Home')fit(temporal)
        else if(e.key==='+'||e.key==='=')zoom(1.2)
        else if(e.key==='-')zoom(.82)
        else if(e.key==='ArrowLeft'||e.key==='ArrowRight')move({...cam,yaw:cam.yaw+(e.key==='ArrowLeft'?-.1:.1)})
        else if(e.key==='ArrowDown'||e.key==='ArrowUp')move({...cam,pitch:clamp(.09,cam.pitch+(e.key==='ArrowUp'?.08:-.08),1.52)})
        else return
        e.preventDefault()
      }}
      onPointerDown={e=>{
        if (review || (e.target as Element).closest('button') || e.button!==0) return
        grab.current={x:e.clientX,y:e.clientY,cam,slide:e.shiftKey}
        e.currentTarget.setPointerCapture(e.pointerId)
      }} onPointerMove={e=>{
        const g=grab.current
        if(!g || review || !e.currentTarget.hasPointerCapture(e.pointerId))return
        const x=e.clientX-g.x,y=e.clientY-g.y
        move(g.slide ? {...g.cam,dx:clamp(-5,g.cam.dx+x/w,5),dy:clamp(-5,g.cam.dy+y/h,5)}
          : {...g.cam,yaw:g.cam.yaw+x*.007,pitch:clamp(.09,g.cam.pitch-y*.006,1.52)})
      }} onLostPointerCapture={()=>{grab.current=undefined}}
      onWheel={e=>{if(!review)zoom(Math.exp(-clamp(-120,e.deltaY,120)/480))}}
      onDoubleClick={e=>{if(!review && !(e.target as Element).closest('button')) fit(temporal)}}>
      <svg width={w} height={h} className="orbMap" aria-hidden>
        <defs>
          {['actor','create','network','version'].map(k=><marker key={k} id={'arrow3'+k}
            markerUnits="userSpaceOnUse" markerHeight="8" markerWidth="9" orient="auto" refX="8" refY="4">
            <path d="M0 0L9 4L0 8L2 4Z" fill={'var(--'+k+')'}/>
          </marker>)}
        </defs>
        {grid.floors.map(({x,z,color},i)=>{
          const dx=grid.width/2,dz=grid.length/2
          const border=(y:number)=>[point([x-dx,y,z-dz]),point([x+dx,y,z-dz]),point([x+dx,y,z+dz]),point([x-dx,y,z+dz])].join(' ')
          return <g key={i} stroke={color} fill={color}>
            <polygon points={border(-.17)} fillOpacity=".025" strokeOpacity=".22"/>
            <polygon points={border(0)} fillOpacity=".055" strokeOpacity=".55"/>
            {[1,2,3,4,5,6,7].map(j=><g key={j} fill="none" strokeOpacity=".14" strokeWidth=".65">
              <polyline points={point([x-dx+j*dx/4,0,z-dz])+' '+point([x-dx+j*dx/4,0,z+dz])}/>
              <polyline points={point([x-dx,0,z-dz+j*dz/4])+' '+point([x+dx,0,z-dz+j*dz/4])}/>
            </g>)}
          </g>
        })}
        {temporal && <g stroke="var(--accent)" data-testid="time-ruler">
          {plane!=null&&<polygon points={[point([x0,plane,z0]),point([-x0,plane,z0]),point([-x0,plane,-z0]),point([x0,plane,-z0])].join(' ')}
            fill="var(--accent)" fillOpacity=".044" strokeDasharray="4 4" strokeOpacity=".35"/>}
          <polyline points={point([x0,.58,z0])+' '+point([x0,.58+grid.lift,z0])} strokeOpacity=".6"/>
          {(grid.duration===0?[0]:[0,.25,.5,.75,1]).map(rate=>{
            const {x,y}=look([x0,.58+grid.lift*rate,z0])
            return <g key={rate}>
              <line x1={x-4} x2={x+4} y1={y} y2={y}/>
              <text x={x-9} y={y+3} fontSize="10" textAnchor="end" className="mono" fill="var(--accent)" stroke="none">{axisLabel(grid.duration*rate)}</text>
            </g>
          })}
        </g>}
        {ordered.map(({i,x,y})=>{
          const [wx,,wz]=grid.nodes[i],ground=look([wx,0,wz])
          return <g key={i} opacity={visible.has(events[i].id)?.43:.09} stroke="var(--muted)">
            <line x1={x} y1={y} x2={ground.x} y2={ground.y} strokeDasharray="2 4"/>
            <ellipse cx={ground.x} cy={ground.y} rx={radii.get(i)!*.7} ry={radii.get(i)!*.7*Math.sin(cam.pitch)} fill="none"/>
          </g>
        })}
        {trace.links.map(([a,b,kind],i)=>{
          const from=ids.get(a)!, to=ids.get(b)!
          const {x,y}=projections[from],end=projections[to]
          const [xa,ya,za]=grid.nodes[from],[xb,yb,zb]=grid.nodes[to]
          const c=look([(xa+xb)/2,(ya+yb)/2+(kind==='network'?1.8:kind==='actor'?.65:.15),(za+zb)/2])
          const length=Math.hypot(end.x-c.x,end.y-c.y)||1
          const d=(radii.get(to)!+3)/length
          const path='M'+[x,y]+' Q'+[c.x,c.y,end.x-(end.x-c.x)*d,end.y-(end.y-c.y)*d]
          const lit=visible.has(a)&&visible.has(b)&&(!p.path.length||p.path[p.path.indexOf(a)+1]===b)
          const color='var(--'+kind+')'
          return <g key={i} opacity={lit?1:.13}>
            <path data-kind={kind} d={path} stroke={color} fill="none" strokeWidth={a===active||b===active?2.6:1.65}
              strokeDasharray={kind==='actor'?'5 4':undefined} markerEnd={'url(#arrow3'+kind+')'}/>
            {lit && (p.playing || p.path.length>0) && <circle r="3.3" fill={color} className="flowDot">
              <animateMotion path={path} dur="1.5s" repeatCount="indefinite"/>
            </circle>}
          </g>
        })}
      </svg>
      {grid.floors.map(({host,x,z,color},i)=>{
        const loc=look([x,0,z+grid.length/2])
        return <button className="machine mono" key={i} data-action="machine" disabled={review}
          style={{left:loc.x,top:loc.y+11,color}} title={t('聚焦此主机','Focus host')}
          onClick={()=>pivot(host[Math.floor(host.length/2)])}>{abbreviated(view(events[host[0]]).host,16)} · {host.length}</button>
      })}
      {ordered.map(({x,y,i})=>{
        const e=events[i],item=view(e)
        const {Icon,tone,label}=opInfo(e.op,t)
        const diameter=Math.round(radii.get(i)!)*2
        const shape=['read','partial','replace','file'].includes(e.op)?'file':e.op==='auth'?'identity':['create','process'].includes(e.op)?'process':'wire'
        return <button key={e.id} disabled={review} data-action="orb" className={['orb',shape,tone,active===e.id?'picked':'',
          seed===e.id?'anchor':'',visible.has(e.id)?'':'dim'].join(' ')}
          title={item.host+' · '+eventTitle(item)+' · '+label} aria-pressed={active===e.id} style={{left:x,top:y,width:diameter,height:diameter}}
          aria-label={item.host+' · '+eventTitle(item)+' · '+label+(seed===e.id?t(' · 起点',' · Seed'):'')}
          aria-keyshortcuts="Alt+Enter"
          onKeyDown={ev=>{if(ev.altKey&&ev.key==='Enter'){ev.preventDefault();if(!ev.repeat)restart(e)}}}
          onPointerEnter={()=>over(i)} onPointerLeave={()=>over(undefined)}
          onClick={()=>select(e)} onDoubleClick={()=>restart(e)}><i><Icon/></i>
          {shown.has(i) && <span className={above.has(i)?'above':undefined}>{abbreviated(eventTitle(item),15)}</span>}</button>
      })}
      <button className="outline clockMode" aria-pressed={temporal} data-action="time-axis" disabled={review||recording}
        title={t('切换高度含义，显示实际时间差或事件顺序','Switch vertical scale between elapsed time and event order')}
        onClick={()=>{fit(!temporal);timeAxis(!temporal)}}><Clock3/>{t('时间轴','Time axis')}</button>
      <div className="orbCaption"><Orbit/>{temporal?t('高度表示距首条观测的时间','Height shows elapsed time since first event'):<> {grid.floors.length} {t('个主机区域','host zones')} · {t('拖动旋转，Shift 平移，滚轮缩放','Drag to orbit · Shift to pan · Wheel to zoom')}</>}</div>
      {trace.truncated&&<button className="warning truncated" onClick={p.expand}>{t('结果截断，调整限制','Truncated. Adjust limits')}</button>}
      {error && <button className="warning orbitHint" role="alert" onClick={()=>fail('')}>{error} ×</button>}
      {saved && <span className="badge orbitHint">{t('已保存镜头轨迹','Camera recording saved')}</span>}
      <div className="orbLegend">{['version','actor','network','create'].filter(k=>trace.links.some(l=>l[2]===k)).map(k=>
        <span className="key" key={k}><i style={{borderColor:'var(--'+k+')',borderTopStyle:k==='actor'?'dashed':'solid'}}/>{relation(k,t)}</span>)}</div>
    </div>
    <div className="graphFoot orbitFoot">
      <button data-action="rec" className="record" aria-pressed={recording} disabled={review}
        title={t('最多 5 分钟。仅录制镜头、播放位置和选择次序。切换查询前请保存。','Up to 5 minutes. Camera, cursor and selection only. Save before changing query.')}
        onClick={()=>{
          if(recording){stop();return}
          replay(false);fail('');tick(0);savedAs(false);record(true)
          start.current=performance.now()
          frames.current=[sample.current!]
        }}>{recording?<Square/>:<Circle/>}{recording?t('停止','Stop'):t('录制','Record')}</button>
      <button className="icon" data-action="replay-orbit" disabled={!tape||recording} title={t('回放录制','Play recording')}
        onClick={()=>{play(false);timeAxis(tape?.version===2);replay(!review)}}>{review?<Square/>:<Play/>}</button>
      <button className="icon" data-action="save-orbit" title={t('另存镜头轨迹','Save recording')} disabled={!tape||recording||review||p.locked} onClick={save}><Save/></button>
      <button className="icon" data-action="load-orbit" title={t('打开同查询录制','Open recording for this query')} disabled={recording||review} onClick={open}><FolderOpen/></button>
      {(recording||review)&&<code>{(elapsed/1000).toFixed(1)}s</code>}
      <div className="flex"/>
      <button className="icon" data-action="pivot" title={t('聚焦选中事件','Focus selection')} disabled={selected<0||review} onClick={()=>pivot(selected)}><Crosshair/></button>
      <button className="icon" disabled={review} title={t('缩小','Zoom out')} onClick={()=>zoom(.8)}><Minus/></button>
      <button className="percent mono" disabled={review} title={t('实际大小','Reset zoom')} onClick={()=>move({...cam,scale:1})}>{Math.round(cam.scale*100)}%</button>
      <button className="icon" disabled={review} title={t('放大','Zoom in')} onClick={()=>zoom(1.25)}><Plus/></button>
      <button className="icon" data-action="fit-orbit" disabled={review} title={t('恢复视角','Fit map')} onClick={()=>fit(temporal)}><Focus/></button>
    </div>
  </>
}

export type { Tape }
