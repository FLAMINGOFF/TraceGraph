import {useEffect,useRef,useState} from 'react'
import {Minus,Plus,RotateCcw} from 'lucide-react'
import {Translate} from './model'

// Numeric projection is also the whole data contract of the secondary display.
// Indices are local to this view. No timestamps, labels, case keys or raw IDs.
export type Projection={
  nodes:[frame:number,host:number,lane:number,stack:number][]
  edges:[from:number,to:number,relation:number][]
  frames:number;frame:number;hosts:number;selected:number
}
export const pigments=['--accent','--purple','--blue','--orange','--version','--error']
export const color=(i:number)=>'var('+pigments[i]+')'
export const lanes=(t:Translate)=>[t('主机','Hosts'),t('进程','Processes'),t('文件','Files'),t('身份','Identity'),t('网络','Network'),t('告警','Alerts')]
export type Camera={yaw:number;pitch:number;zoom:number}
export const home={yaw:-.37,pitch:.52,zoom:1}
const clamp=(v:number,lo:number,hi:number)=>Math.max(lo,Math.min(v,hi))
type Spot={x:number;y:number;depth:number;k:number}
type Props={scene:Projection;t:Translate;camera:Camera;move:(next:Camera)=>void
  choose?:(n:number)=>void;names?:string[];hosts?:string[];caption?:string}
type Hit=Spot & {i:number;radius:number}
const palette=(style:CSSStyleDeclaration,key:string)=>style.getPropertyValue(key).trim()

// Camera transform and perspective divide in scene units. The same camera is
// used for A and B. Empty rows remain in place as the reconstruction grows.
function render(canvas:HTMLCanvasElement, props:Props, hover:number){
  const {scene:{nodes,edges,frames,frame,hosts,selected},camera:{pitch,yaw,zoom},names}=props
  const w=canvas.clientWidth,h=canvas.clientHeight,dpr=Math.min(devicePixelRatio,2)
  const ctx=canvas.getContext('2d')
  if(!ctx||!w||!h)return []
  canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr)
  ctx.scale(dpr,dpr)
  const style=getComputedStyle(canvas)
  const colors=pigments.map(key=>palette(style,key))
  const strokes=['--actor','--version','--network','--create','--muted'].map(key=>palette(style,key))
  const tint=palette(style,'--text'),muted=palette(style,'--muted'),base=palette(style,'--canvas')
  const unit=Math.min(w/2.75,h/1.92)*zoom
  const span=clamp(w/unit/2.8*zoom,1,2.3)
  const c=Math.cos(yaw),s=Math.sin(yaw),a=Math.cos(pitch),b=Math.sin(pitch)
  function project(x:number,y:number,z:number):Spot{
    const dx=x*c-z*s,dz=z*c+x*s
    const depth=dz*a+y*b, k=5/(5-depth)
    return {x:w*.5+dx*k*unit,y:h*.49+(dz*b-y*a)*k*unit,depth,k}
  }
  const xPos=(i:number)=>span*(frames>1?i/(frames-1)*2-1:0)
  const zPos=(i:number)=>hosts>1?1.18*i/(hosts-1)-.59:0
  function line(from:Spot,to:Spot,stroke:string,alpha:number,width=1){
    ctx!.beginPath();ctx!.moveTo(from.x,from.y);ctx!.lineTo(to.x,to.y)
    ctx!.lineWidth=width;ctx!.strokeStyle=stroke;ctx!.globalAlpha=alpha;ctx!.stroke()
  }
  function circle(p:Spot,radius:number,fill:string,alpha:number,ring=false){
    ctx!.globalAlpha=alpha;ctx!.beginPath();ctx!.arc(p.x,p.y,radius,0,Math.PI*2)
    if(ring){ctx!.strokeStyle=fill;ctx!.lineWidth=1.5;ctx!.stroke()}
    else{ctx!.fillStyle=fill;ctx!.fill()}
  }
  const floor=-.42
  const glow=ctx.createRadialGradient(w/2,h*.57,0,w/2,h*.57,Math.max(w,h)*.63)
  glow.addColorStop(0,palette(style,'--active'));glow.addColorStop(1,base)
  ctx.globalAlpha=.36;ctx.fillStyle=glow;ctx.fillRect(0,0,w,h)
  for(let i=-12;i<=12;i++){
    const x=span*i/10
    line(project(x,floor,-.84),project(x,floor,.84),muted,i%2?.10:.19)
  }
  for(let j=-8;j<=8;j++){
    line(project(-1.2*span,floor,j/10),project(1.2*span,floor,j/10),muted,j%2?.1:.19)
  }
  const step=Math.max(1,Math.ceil(hosts/8))
  for(let i=0;i<hosts;i+=step){
    const z=zPos(i),p=project(-span,floor,z)
    line(p,project(span,floor,z),colors[0],.45,1.4)
    if(w>470&&h>260&&props.hosts?.[i]&&nodes.some(n=>n[1]===i)){
      ctx.globalAlpha=1;ctx.font='11px monospace';ctx.fillStyle=muted;ctx.textAlign='center'
      ctx.fillText(props.hosts[i],p.x,p.y+18,90)
    }
  }
  const playhead=xPos(frame)
  line(project(playhead,floor,-.86),project(playhead,floor,.86),colors[2],.85,2)
  const points=nodes.map(([when,host,lane,stack],i)=>{
    const x=xPos(when),z=zPos(host)+.05*(stack%5)
    const y=[-.07,.24,.015,.36,.125,.48][lane]+.052*(Math.floor(stack/5)%4)
    const foot=project(x,floor,z),p=project(x,y,z)
    return {...p,i,lane,foot,radius:clamp(Math.sqrt(unit)*.54*p.k,4,13)*(nodes.length>120?.56:1)}
  })
  const active=hover>=0?hover:selected
  const neighbors=new Set<number>()
  for(const [f,g] of edges){
    if(f===active)neighbors.add(g)
    if(g===active)neighbors.add(f)
  }
  for(const point of points){
    const paint=colors[point.lane]
    line(point.foot,point,paint,nodes.length>80?.12:.35)
    circle(point.foot,2,paint,.66)
  }
  // Draw projected, elevated arcs. The tangent at 75% gives each link an
  // arrow even if endpoints are close in the depth dimension.
  for(const [f,g,kind] of edges){
    const src=points[f],dst=points[g],paint=strokes[kind]
    const emphasis=f===active||g===active
    const dx=dst.x-src.x,dy=dst.y-src.y
    const arc=Math.min(Math.hypot(dx,dy)*.26,unit*.3)
    const alpha=emphasis?.98:points.length>90?.4:.73
    ctx.globalAlpha=alpha;ctx.strokeStyle=paint;ctx.lineWidth=emphasis?2.7:1.6
    ctx.setLineDash(kind===0?[5,5]:[]);ctx.beginPath();ctx.moveTo(src.x,src.y)
    ctx.quadraticCurveTo(src.x+dx*.5,src.y+dy*.5-arc,dst.x,dst.y)
    ctx.stroke();ctx.setLineDash([])
    if(Math.hypot(dx,dy)<38)continue
    ctx.save()
    ctx.translate(src.x+dx*.72,src.y+dy*.72-2*arc*.72*.28)
    ctx.rotate(Math.atan2(dy+.88*arc,dx))
    ctx.beginPath();ctx.moveTo(5,0);ctx.lineTo(-4,-4);ctx.lineTo(-4,4);ctx.closePath()
    ctx.fillStyle=paint;ctx.fill();ctx.restore()
  }
  const sorted=points.slice().sort((x,y)=>x.depth-y.depth)
  for(const point of sorted){
    const {x,y,i,radius:r,lane}=point,paint=colors[lane]
    const emphasized=i===active||i===selected
    if(emphasized||nodes[i][0]===frame||neighbors.has(i)){
      circle(point,r+10,paint,.12);circle(point,r+5,paint,emphasized?.94:.5,true)
    }
    const bead=ctx.createRadialGradient(x-.3*r,y-.36*r,r*.03,x,y,r)
    bead.addColorStop(0,'#fff');bead.addColorStop(.46,paint);bead.addColorStop(1,base)
    ctx.globalAlpha=1;ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2)
    ctx.fillStyle=bead;ctx.fill();circle(point,r,paint,.95,true)
  }
  const occupied:{x:number;y:number;w:number}[]=[]
  ctx.font='12px sans-serif'
  ctx.textAlign='left'
  const score=(i:number)=>i===active?3:i===selected?2:neighbors.has(i)?1:0
  for(const point of sorted.slice().sort((x,y)=>score(y.i)-score(x.i))){
    const {x,y,i,lane,radius}=point
    if(!names?.[i]||(!score(i)&&points.length>32))continue
    const width=Math.min(w*.5,ctx.measureText(names[i]).width+15)
    if(x<0||x>w||y<0||y>h)continue
    for(const [left,top] of [[x-width/2,y-radius-37],[x-width/2,y+radius+15],[x+radius+11,y-11],[x-radius-width-11,y-11]]){
      const l=clamp(left,3,w-width-3)
      if(top<6||top+23>h-6||occupied.some(box=>l<box.x+box.w+4&&l+width>box.x-4&&Math.abs(top-box.y)<25))continue
      if(points.some(p=>p.x>l-8&&p.x<l+width+8&&p.y>top-8&&p.y<top+31))continue
      line(point,{...point,x:l+width/2,y:top+11},colors[lane],.58)
      ctx.globalAlpha=.95;ctx.fillStyle=base;ctx.beginPath();ctx.roundRect(l,top,width,22,5);ctx.fill()
      ctx.strokeStyle=i===active?colors[lane]:palette(style,'--outline');ctx.lineWidth=1;ctx.stroke()
      ctx.globalAlpha=1;ctx.fillStyle=i===active?colors[lane]:tint;ctx.fillText(names[i],l+7,top+15,width-14)
      occupied.push({x:l,y:top,w:width})
      break
    }
  }
  return sorted
}

export function Chronosphere(props:Props){
  const {camera,move,t}=props
  const canvas=useRef<HTMLCanvasElement>(null),hits=useRef<Hit[]>([])
  const [hover,setHover]=useState(-1)
  const drag=useRef<{x:number;y:number;origin:Camera}>()
  useEffect(()=>{
    const node=canvas.current!
    const redraw=()=>{hits.current=render(node,props,hover)}
    const observer=new ResizeObserver(redraw)
    observer.observe(node);redraw()
    return ()=>observer.disconnect()
  },[props,hover])
  const hit=(x:number,y:number)=>hits.current.slice().reverse().find(p=>Math.hypot(p.x-x,p.y-y)<p.radius+6)?.i??-1
  const zoom=(step:number)=>move({...camera,zoom:clamp(camera.zoom+step,.4,3)})
  const alt=t('拖动旋转，滚轮缩放。方向键旋转，Home 复位。','Drag to orbit, scroll to zoom. Arrow keys rotate, Home resets.')
  return <div className="v6Space">
    <canvas ref={canvas} tabIndex={0} role="img" aria-label={alt} onWheel={e=>zoom(e.deltaY<0?.1:-.1)}
      onPointerDown={e=>{e.currentTarget.setPointerCapture(e.pointerId);drag.current={x:e.clientX,y:e.clientY,origin:camera}}}
      onPointerMove={e=>{
        const d=drag.current
        if(d){
          setHover(-1)
          move({...camera,yaw:d.origin.yaw+(e.clientX-d.x)/120,pitch:clamp(d.origin.pitch+(e.clientY-d.y)/160,-1.45,1.45)})
        }else setHover(hit(e.nativeEvent.offsetX,e.nativeEvent.offsetY))
      }}
      onPointerLeave={()=>setHover(-1)} onPointerCancel={()=>drag.current=undefined}
      onPointerUp={e=>{
        const d=drag.current;drag.current=undefined
        if(!d||Math.hypot(e.clientX-d.x,e.clientY-d.y)>4)return
        const i=hit(e.nativeEvent.offsetX,e.nativeEvent.offsetY)
        if(i>=0)props.choose?.(i)
      }}
      onKeyDown={e=>{
        if(e.key==='Home')move(home)
        else if(e.key==='+'||e.key==='=')zoom(.1)
        else if(e.key==='-')zoom(-.1)
        else if(e.key==='ArrowLeft'||e.key==='ArrowRight')move({...camera,yaw:camera.yaw+(e.key==='ArrowLeft'?-.12:.12)})
        else if(e.key==='ArrowUp'||e.key==='ArrowDown')move({...camera,pitch:clamp(camera.pitch+(e.key==='ArrowUp'?-.1:.1),-1.45,1.45)})
        else return
        e.preventDefault()
      }}/>
    <div className="v6Camera">
      <button className="icon" aria-label={t('放大','Zoom in')} onClick={()=>zoom(.15)}><Plus/></button>
      <button className="icon" aria-label={t('缩小','Zoom out')} onClick={()=>zoom(-.15)}><Minus/></button>
      <button className="icon" aria-label={t('重置相机','Reset camera')} onClick={()=>move(home)}><RotateCcw/></button>
    </div>
    {props.caption&&<div className="v6Caption">{props.caption}</div>}
    {hover>=0&&props.names?.[hover]&&<output className="v6Tip">{props.names[hover]}</output>}
  </div>
}
