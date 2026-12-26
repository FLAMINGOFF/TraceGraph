import {useEffect, useRef, useState} from 'react'
import {ArrowDown, ArrowUp, BookPlus, CheckCircle2, FileInput, FilePlus2, MessageSquare, Play, Plus, RotateCcw, Save, Send, Trash2, X} from 'lucide-react'
import {Tools,Status,useRequest,pinned,labels,ReferenceList} from './Desk'
import {abbreviated,codeOf} from './model'
import {call} from './bridge'

type Kind='summary'|'ask'|'rules'|'gaps'|'models'|'exclude'|'memo'
type Step={type:Kind;value?:string}
type Book={title:string;steps:Step[];by?:string;at:number;run_id:string;id:string}
type Notebook={books:Book[];outputs:{type:Kind;text:string;refs:string[]}[]}
const initial:Step[]=[{type:'summary'},{type:'rules'},{type:'gaps'}]

export function Journal(p:Tools){
  const {t,masked,trace,current}=p,label=labels(p)
  const request=useRequest<Notebook>(),listing=useRequest<Notebook>()
  const [steps,set]=useState<Step[]>(initial),[title,name]=useState('')
  const [type,pick]=useState<Kind>('ask'), [saved,confirm]=useState(false)
  const [upto,subset]=useState(0)
  const [library,browse]=useState(false)
  const categories:Record<Kind,string>={
    summary:t('查询摘要','Summary'),rules:t('规则匹配','Rule matches'),gaps:t('证据缺口','Evidence gaps'),
    ask:t('问题','Question'),models:t('模型排序','Rank with models'),exclude:t('移除观测','Exclude event'),memo:t('批注','Note'),
  }
  const load=()=>{void listing.run('journal',{...pinned(p),command:'list'})}
  useEffect(load,[p.refCase])
  const books=listing.data?.books??[]
  const update=(next:Step[])=>{request.clear();confirm(false);set(next)}
  const add=()=>{
    const value=type==='exclude'?trace.events.find(e=>e.id!==p.seed.id)?.id:type==='ask'||type==='memo'?'':undefined
    update([...steps,{type,value}])
  }
  const swap=(i:number,j:number)=>{
    const next=[...steps]
    ;[next[i],next[j]]=[next[j],next[i]]
    update(next)
  }
  const options=trace.events.filter(e=>e.id!==p.seed.id)
  const valid=(s:Step)=>s.type==='exclude'?options.some(e=>e.id===s.value):
    s.type==='ask'||s.type==='memo'?!!s.value?.trim():true
  const heavy=(kind:Kind)=>kind==='exclude'||kind==='models'
  const atCap=heavy(type)&&steps.filter(step=>heavy(step.type)).length>=4
  const invalid=!steps.length||!steps.every(valid)
  const submit=async(command:'run'|'save',length=steps.length)=>{
    request.clear();confirm(false);subset(length)
    const result=await request.run('journal',{...pinned(p),command,title:title.trim()||t('临时调查','Draft'),steps:steps.slice(0,length),language:t('zh','en')})
    if(!result||command==='run')return
    confirm(true);load()
  }
  const busy=request.pending
  return <>
    <p className="muted">{t('在当前查询上按顺序运行单元，或运行至选中步骤。保存后可在该案件复用。只执行列出的操作，不运行代码。',
      'Run a sequence or stop at one cell. Saved workflows can be reused in this case. Only the listed operations are available.')}</p>
    <div className="inline notebookBar">
      <button type="button" disabled={busy} className="outline" aria-pressed={library} data-action="open-books" onClick={()=>browse(!library)}>
        <BookPlus/>{t('已保存','Library')} · {books.length}</button>
      <div className="flex"/>
      <Status {...listing}/>
      {saved&&<span className="badge" data-testid="book-saved"><CheckCircle2 size={14}/>{t('已保存','Saved')}</span>}
      <Status {...request}/>
      <button type="button" data-action="save-book" disabled={busy||current.role==='viewer'||invalid||!title.trim()} className="outline"
        onClick={()=>void submit('save')}><Save/>{t('保存副本','Save copy')}</button>
      <button type="button" data-action="run-book" disabled={busy||invalid} className="primary"
        onClick={()=>void submit('run')}><Play/>{t('全部运行','Run all')}</button>
    </div>
    {library&&<div className="choiceList">
      {books.map((book,i)=>
        <button className="lineItem" key={i} disabled={busy||masked} data-action="open-book"
          onClick={()=>{update(book.steps);name(book.title);browse(false)}}>
          <span>{masked?'#'+(i+1):book.title}<small>{book.steps.length} {t('步','steps')} · {book.run_id.slice(0,10)}</small></span>
          {t('替换当前草稿','Replace current draft')}</button>)}
      {masked&&<p className="muted">{t('查看已保存的文字需要先关闭遮盖。','Reveal locally before opening saved text.')}</p>}
      {!books.length&&<p className="muted">{t('还没有保存笔记。','No saved books.')}</p>}
    </div>}
    <form className="inline bookForm" onSubmit={e=>{e.preventDefault();add()}}>
      <input value={title} maxLength={120} disabled={busy} data-action="book-title"
        placeholder={t('为工作流命名后即可保存','Name this workflow to save a copy')} onChange={e=>{name(e.target.value);confirm(false)}}/>
      <select aria-label={t('单元类型','Cell type')} data-action="cell-type" value={type} onChange={e=>pick(e.target.value as Kind)}>
        {Object.entries(categories).map(([k,v])=><option key={k} value={k}>{v}</option>)}
      </select>
      <button className="outline" data-action="add-cell" disabled={busy||steps.length>=24||atCap||type==='exclude'&&trace.events.length<2}>
        <Plus/>{t('添加单元','Add cell')}</button>
    </form>
    {atCap&&<small className="muted">{t('模型与移除单元合计上限为 4 步。','Up to four ranking and exclusion cells combined.')}</small>}
    {steps.map((s,i)=>{
      const output=i<upto?request.data?.outputs?.[i]:undefined
      const edit=(value:string)=>update(steps.map((c,j)=>j===i?{...s,value}:c))
      return <div className="cell" key={i}>
        <div className="inline">
          <code>{String(i+1).padStart(2,'0')}</code>
          <button type="button" className="icon" title={t('运行至此处','Run through here')} disabled={busy||!steps.slice(0,i+1).every(valid)}
            onClick={()=>void submit('run',i+1)}><Play/></button>
          <strong>{categories[s.type]}</strong>
          <div className="flex"/>
          <button className="icon" disabled={busy||i===0} title={t('上移','Move up')} onClick={()=>swap(i,i-1)}><ArrowUp/></button>
          <button className="icon" disabled={busy||i+1===steps.length} title={t('下移','Move down')} onClick={()=>swap(i,i+1)}><ArrowDown/></button>
          <button className="icon" disabled={busy} title={t('移除','Remove')} onClick={()=>update(steps.filter((_,j)=>i!==j))}><Trash2/></button>
        </div>
        {(s.type==='ask'||s.type==='memo')&&<textarea data-action="cell-text" spellCheck={false} rows={2} placeholder={categories[s.type]}
          disabled={busy} value={s.value||''} maxLength={2048} onChange={e=>edit(e.target.value)}/>}
        {s.type==='exclude'&&<select aria-label={categories.exclude} value={s.value||''} disabled={busy}
          onChange={e=>edit(e.target.value)}>
          {!options.some(e=>e.id===s.value)&&<option value="">{t('从当前查询选择','Choose from this query')}</option>}
          {options.map((e,j)=><option key={j} value={e.id}>{label(e.id)}</option>)}</select>}
        {output&&<div className="cellResult" data-testid="cell-result">
          <p>{masked&&s.type==='memo'?t('已遮盖批注','Note masked'):output.text}</p>
          <ReferenceList {...{p,label}} ids={output.refs||[]}/>
        </div>}
      </div>
    })}
    <small className="muted">{t('草稿会在关闭工作台时清除。保存到普通案件的笔记是明文。','Drafts disappear when the workbench closes. Unprotected cases store notes in plaintext.')}</small>
  </>
}

type Answer={
  answer:string;citations:string[];documents:{id:string;title:string;excerpt:string}[]
  checks:{model:string;topic:string;status:string}[]; verified:boolean
}
type Article={id:string;title:string}
type Turn={question:string;answer:Answer}
export function Consult(p:Tools){
  const {t,masked,current}=p,label=labels(p)
  const [dialog,append]=useState<Turn[]>([]), [draft,type]=useState(''),[models,enable]=useState(false)
  const [title,name]=useState(''),[article,edit]=useState(''),[writing,author]=useState(false)
  const [picker,fail]=useState(''),[opening,browse]=useState(false)
  const req=useRequest<Answer>(),kb=useRequest<Article>()
  const end=useRef<HTMLDivElement>(null)
  const ask=async()=>{
    const question=draft.trim()
    if(!question||req.pending)return
    const answer=await req.run('consult',{...pinned(p),question,model:models&&!masked,
      history:dialog.slice(-8).map(m=>m.question),language:t('zh','en')})
    if(answer){type('');append([...dialog,{question,answer}].slice(-12))}
  }
  useEffect(()=>{end.current?.scrollIntoView({block:'nearest'})},[dialog])
  const save=async()=>{
    const item=await kb.run('knowledge',{...pinned(p),title:title.trim(),text:article.trim()})
    if(item){author(false);name('');edit('');fail('')}
  }
  const pick=async()=>{
    fail('');browse(true)
    try{
      const response=await call('read_article')
      if(!response.cancelled)edit(response.text)
    }catch(err){fail(codeOf(err))}
    finally{browse(false)}
  }
  const suggestions=[t('哪些关系存在证据缺口？','Which links have evidence gaps?'),
    t('有哪些网络事件？','Which network events are present?'),t('有哪些上游输入？','What are the upstream inputs?')]
  const verdict:Record<string,string>={
    offline:t('内置检索','Built-in retrieval'),agree:t('一致','Agrees'),disagree:t('分歧','Differs'),unavailable:t('不可用','Unavailable'),
  }
  return <>
    <p className="muted">{t('仅使用当前查询与案件内的知识条目。事件引用可回查，知识条目仅供参考。追问会携带最近的问题。',
      'Use the current query and case library. Inspect event citations separately from background articles. Follow-ups include recent questions.')}</p>
    <div className="inline">
      <button className="outline" disabled={masked||current.role==='viewer'||kb.pending||opening} data-action="compose-article"
        title={masked?t('本地显示原值后可添加资料','Reveal locally first'):undefined}
        onClick={()=>{author(!writing);kb.clear();fail('')}}>{writing?<X/>:<FilePlus2/>}{t('添加知识','Add knowledge')}</button>
      <div className="flex"/>
      <label className="tick"><input type="checkbox" data-action="consult-model" disabled={masked||req.pending} checked={!masked&&models} onChange={e=>enable(e.target.checked)}/>
        {t('本机模型交叉复核','Cross-check locally')}</label>
      <button className="icon" title={t('清除对话','Clear conversation')} disabled={req.pending}
        onClick={()=>{append([]);type('');req.clear()}}><RotateCcw/></button>
    </div>
    {models&&!masked&&<p className="warning" data-testid="model-warning">{t('当前问题会发给本机 Ollama。若设置 TRACEGRAPH_GROUNDED_QUOTES=1 且分类一致，还会发出最多 4 段检索到的知识库原文，每段最多 480 个字符，用于核对引文。请勿提交敏感内容。',
      'The current question goes to local Ollama. With TRACEGRAPH_GROUNDED_QUOTES=1 and matching classifications, up to four retrieved article excerpts of 480 characters each can also be sent for quotation. Keep sensitive information out of both.')}</p>}
    {writing?<form className="v3Editor" onSubmit={e=>{e.preventDefault();void save()}}>
      <label>{t('标题','Article title')}<input data-action="article-title" spellCheck={false} required maxLength={120} value={title} onChange={e=>name(e.target.value)}/></label>
      <label>{t('正文 · 仅保存文本','Body · plain text only')}
        <textarea required rows={8} spellCheck={false} maxLength={16000} value={article} data-action="article-body" onChange={e=>edit(e.target.value)}/></label>
      <div className="inline">
        <button type="button" className="outline" disabled={opening||kb.pending} data-action="article-file" onClick={()=>void pick()}>
          <FileInput/>{t('从 TXT 或 MD 载入','Load TXT or MD')}</button>
        <div className="flex"/><Status {...kb}/>{picker&&<span className="warning">{picker}</span>}
        <button className="primary" data-action="article-save" disabled={opening||kb.pending||!title.trim()||!article.trim()}>
          <Save/>{t('保存到案件','Save to case')}</button>
      </div>
      <p className="muted">{t('打开文件后预览并核对文本，保存后对该案成员可见。普通案件的知识条目未加密。',
        'Review the preview before saving. Case members can read saved articles. Ordinary cases store them in plaintext.')}</p>
    </form>:<>
      {masked&&<p className="muted">{t('知识正文与历史提问已遮盖。添加资料或使用本机模型需先在主窗口显示原值。','Article text and past questions are hidden. Reveal values in the main window before adding articles or using local models.')}</p>}
      {kb.data&&<div className="receipt" data-testid="kb-ready">{t('知识条目已保存','Article saved')} · {abbreviated(kb.data.id)}</div>}
      <div className="transcript">
        {dialog.length===0?<div className="labWelcome">
          <MessageSquare/><strong>{t('从一条可以核查的问题开始','Start with a verifiable question')}</strong>
          <div className="scopeTools">{suggestions.map((q,i)=><button className="outline" key={i} onClick={()=>type(q)}>{q}</button>)}</div>
        </div>:dialog.map(({question,answer:a},i)=><div className="turn" key={i} data-testid="dialog-turn">
          <div className="question">{masked?t('已遮盖的问题','Question masked'):question}</div>
          <div className="answer"><p>{a.answer}</p><ReferenceList ids={a.citations} {...{p,label}}/>
            <div className="inline checks"><small className={a.verified?'linked':'warning'}>
              {a.verified?t('引文已核对','Citations checked'):t('缺少已核验引文','Unverified citations')}</small>
              {a.checks.map((v,i)=><span key={i} className={v.status==='disagree'?'warning':'count'}>
                {masked?'':v.model+' · '}{verdict[v.status]||v.status}{v.topic?' · '+v.topic:''}</span>)}
            </div>
            {a.documents.map((doc,j)=><details key={j} className="sourceRow">
              <summary>{masked?t('已遮盖的知识条目','Masked article')+' #'+(j+1):doc.title}</summary>
              <p>{masked?t('在主窗口显示原值后查看。','Reveal locally in the main window to read.'):doc.excerpt}</p>
            </details>)}
          </div>
        </div>)}
        <Status {...req}/><div ref={end}/>
      </div>
      <form className="compose" onSubmit={e=>{e.preventDefault();void ask()}}>
        <textarea spellCheck={false} value={draft} onChange={e=>type(e.target.value)} rows={2} required maxLength={2048}
          placeholder={t('输入问题 · 回车发送，Shift + 回车换行','Ask a question · Enter to send, Shift + Enter for a new line')} data-action="consult"
          onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing){e.preventDefault();void ask()}}} disabled={req.pending}/>
        <button className="primary" data-action="send-question" disabled={req.pending||!draft.trim()}><Send/>{t('提问','Ask')}</button>
      </form>
      <small className="muted">{t('仅保留本次工作台最近 12 轮。关闭时清除。','The last 12 turns stay in this workbench until close.')}</small>
    </>}
  </>
}
