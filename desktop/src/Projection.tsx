import {useEffect,useRef,useState} from 'react'
import {call} from './bridge'
import {codeOf} from './model'
import {Chronosphere,Projection,home,color,lanes} from './Chronosphere'

const channelName='tracegraph-monitor-v6'
type Display=Projection & {english:boolean}
function valid(s:Display){
  const int=(x:number,hi:number)=>Number.isInteger(x)&&x>=0&&x<=hi
  return s&&typeof s.english==='boolean'&&int(s.frames,10000)&&int(s.frame,s.frames-1)&&
    int(s.hosts,10000)&&Array.isArray(s.nodes)&&s.nodes.length<=420&&int(s.selected,s.nodes.length-1)&&
    s.nodes.every(n=>Array.isArray(n)&&n.length===4&&int(n[0],s.frame)&&int(n[1],s.hosts-1)&&int(n[2],5)&&int(n[3],10000))&&
    Array.isArray(s.edges)&&s.edges.length<=20000&&s.edges.every(e=>Array.isArray(e)&&e.length===3&&
      int(e[0],s.nodes.length-1)&&int(e[1],s.nodes.length-1)&&int(e[2],4))
}

export function useProjection(scene:Projection){
  const [active,set]=useState(false),[error,fail]=useState('')
  const current=useRef<Projection>(scene),live=useRef(false),busy=useRef(false)
  const channel=useRef<BroadcastChannel>()
  const send=()=>{
    const {nodes,edges,frames,frame,hosts,selected}=current.current
    channel.current?.postMessage({nodes,edges,frames,frame,hosts,selected,english:document.documentElement.lang==='en'})
  }
  const stop=()=>{
    channel.current?.postMessage(null)
    channel.current?.close()
    channel.current=undefined
    void call('close_screen').catch(()=>{})
  }
  useEffect(()=>{
    live.current=true
    return ()=>{live.current=false;if(channel.current)stop()}
  },[])
  useEffect(()=>{current.current=scene;send()},[scene])
  useEffect(()=>{
    if(!active)return
    const timer=window.setInterval(send,800)
    return ()=>clearInterval(timer)
  },[active])
  async function toggle(){
    if(busy.current)return
    if(active){stop();set(false);return}
    busy.current=true;fail('')
    try{
      channel.current=new BroadcastChannel(channelName)
      await call('open_screen')
      if(!live.current){stop();return}
      channel.current.onmessage=event=>{
        if(event.data==='ready')send()
        if(event.data==='closed'){
          channel.current?.close();channel.current=undefined;set(false)
        }
      }
      send();set(true)
    }catch(err){
      channel.current?.close();channel.current=undefined
      fail(codeOf(err))
    }finally{busy.current=false}
  }
  return {active,error,toggle}
}

export function Monitor(){
  const [scene,show]=useState<Display>(),[camera,move]=useState(home)
  useEffect(()=>{
    const channel=new BroadcastChannel(channelName)
    let clear=0
    const closed=()=>channel.postMessage('closed')
    channel.onmessage=e=>{
      window.clearTimeout(clear)
      show(valid(e.data)?e.data:undefined)
      clear=window.setTimeout(()=>show(undefined),3200)
    }
    window.addEventListener('pagehide',closed)
    channel.postMessage('ready')
    return ()=>{
      window.removeEventListener('pagehide',closed)
      window.clearTimeout(clear);channel.close()
    }
  },[])
  const t=(zh:string,en:string)=>scene?.english?en:zh
  return <div className="v6Monitor">
    <div>TraceGraph <span className="badge">{t('匿名拓扑','Anonymous topology')}</span>
      {scene&&<code>{scene.frame+1} / {scene.frames}</code>}
    </div>
    {scene?<><Chronosphere {...{scene,t,camera,move}}/>
      <div>{lanes(t).map((v,i)=><span key={i} style={{color:color(i)}}>{i===0?t('主机活动','Host events'):v} · {scene.nodes.filter(n=>n[2]===i).length}</span>)}</div>
    </>:<span>Waiting for projection · 等待投屏</span>}
  </div>
}
