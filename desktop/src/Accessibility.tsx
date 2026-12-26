import {useEffect, useState} from 'react'
import {Accessibility, Contrast, Eye, Keyboard, PauseCircle} from 'lucide-react'
import {Modal} from './Dialogs'
import {Translate} from './model'

function pref(name:string){
  try{return localStorage.getItem('tg-'+name)==='yes'}catch{return false}
}
function useOption(key:string){
  const [enabled,change]=useState(()=>pref(key))
  useEffect(()=>{
    document.documentElement.dataset[key]=enabled?'yes':'no'
    try{localStorage.setItem('tg-'+key,enabled?'yes':'no')}catch{/* session only */}
  },[key,enabled])
  return [enabled,change] as const
}

export default function AccessibilityMenu({t,pause}:{t:Translate;pause:()=>void}){
  const [open,toggle]=useState(false)
  const [colors,palette]=useOption('palette')
  const [reading,read]=useOption('reading')
  const [reduced,motion]=useOption('reduced')
  const title=t('辅助功能与键盘操作','Accessibility and shortcuts')
  const commands=[
    ['F6',t('在主视图的操作区之间移动，按住 Shift 反向移动','Cycle regions in the main view. Shift reverses the order')],
    ['/',t('聚焦时间线搜索框','Focus the timeline search')],
    ['Alt + C',t('打开调查指挥中心','Open the command center')],
    ['Alt + W',t('打开调查工作台','Open the investigation workbench')],
    ['↑ ↓',t('工作台中移动菜单焦点，Enter 选择，→ 进入当前面板','Move between tools. Enter selects. Right focuses the current panel')],
    ['Alt + Enter',t('用焦点所在图节点重新查询','Start a trace at the focused graph node')],
    ['← →',t('在实验曲线上查看相邻坐标','Explore a focused experiment curve')],
    ['Esc',t('关闭对话框或退出专注视图','Close a dialog or leave focus mode')],
  ]
  useEffect(()=>{
    const cycle=(e:KeyboardEvent)=>{
      if(document.querySelector('dialog[open], .veil')||e.defaultPrevented||e.repeat)return
      if(e.key==='F6'&&!e.altKey&&!e.ctrlKey&&!e.metaKey){
        const zones=Array.from(document.querySelectorAll<HTMLElement>('main>header,main>nav,.workspace>*,main>footer'))
          .map(zone=>({zone,focus:zone.querySelector<HTMLElement>('button:enabled,input:enabled,[tabindex="0"]')}))
          .filter(item=>item.focus?.getClientRects().length)
        if(!zones.length)return
        const at=zones.findIndex(({zone})=>zone.contains(document.activeElement))
        const next=at<0?(e.shiftKey?zones.length-1:0):(at+(e.shiftKey?-1:1)+zones.length)%zones.length
        e.preventDefault()
        zones[next].focus?.focus()
      }else if(e.altKey&&!e.ctrlKey&&!e.metaKey&&(e.code==='KeyW'||e.code==='KeyC')&&
        !(e.target instanceof HTMLElement&&e.target.closest('input,select,textarea,[contenteditable]'))){
        const button=document.querySelector<HTMLButtonElement>(e.code==='KeyW'?'[data-action="studio"]:enabled':'[data-action="command"]:enabled')
        if(button){e.preventDefault();button.click()}
      }
    }
    document.addEventListener('keydown',cycle)
    return ()=>document.removeEventListener('keydown',cycle)
  },[])
  useEffect(()=>{
    if(!open)return
    // Native dialogs close for an expired case session too.
    const close=()=>toggle(false)
    window.addEventListener('tg-lock',close)
    return ()=>window.removeEventListener('tg-lock',close)
  },[open])
  return <>
    <button className="icon" aria-label={title} title={title} aria-haspopup="dialog" data-action="accessibility"
      onClick={()=>{pause();toggle(true)}}><Accessibility/></button>
    {open&&<Modal title={title} close={()=>toggle(false)}>
      <div className="v4Options">
        <button role="switch" data-action="palette" aria-checked={colors} onClick={()=>palette(!colors)}>
          <Contrast/><span>{t('色觉友好模式','Colour-safe palette')}<small>{t('增强对比度，用线型区分关系','Higher contrast and distinct line patterns')}</small></span>
          <span className="switch"/>
        </button>
        <button role="switch" data-action="reading" aria-checked={reading} onClick={()=>read(!reading)}>
          <Eye/><span>{t('强化阅读','Reading mode')}<small>{t('放大正文和表单内容，增强焦点提示','Enlarge prose and controls and emphasise focus')}</small></span>
          <span className="switch"/>
        </button>
        <button role="switch" data-action="reduced" aria-checked={reduced} onClick={()=>motion(!reduced)}>
          <PauseCircle/><span>{t('减少动态效果','Reduce motion')}<small>{t('关闭过渡和流动光点，保留手动回放','Disable transitions and flow dots. Manual playback remains available.')}</small></span>
          <span className="switch"/>
        </button>
        <h3><Keyboard/>{t('键盘操作','Keyboard shortcuts')}</h3>
        <dl>{commands.map(([key,description])=><div key={key}>
          <dt><kbd>{key}</kbd></dt><dd>{description}</dd>
        </div>)}</dl>
      </div>
    </Modal>}
  </>
}
