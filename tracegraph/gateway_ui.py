"""A small same-origin operator console. No external dependencies or persistent storage."""
import secrets


def page():
    nonce=secrets.token_urlsafe(24)
    csp=(f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
         "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
    return HTML.replace("@nonce",nonce).encode(),csp


HTML="""<!doctype html><html lang=zh-CN><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>TraceGraph · 网关控制台</title>
<style nonce="@nonce">
*{box-sizing:border-box}body{margin:auto;max-width:1180px;background:#0a121c;color:#e3edf7;font:16px/1.6 "Segoe UI","PingFang SC","Noto Sans CJK SC",sans-serif;padding:5vw}
header,section{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}
header{border-bottom:1px solid #294250;padding-bottom:1.3rem}strong{font:600 18px monospace;color:#60e4cf}
h1{font-size:1.55rem;margin:30px 0 5px}p,label{color:#b1c4d9}
main{display:grid;grid-template-columns:minmax(285px,1fr) minmax(320px,1.6fr);gap:24px;margin-top:2rem}
article,aside{padding:20px 24px;border:1px solid #28404e;background:#101e2c;border-radius:13px}
button,input,select{border-radius:6px;background:#0c1723;color:inherit;padding:10px 14px;border:1px solid #395263;font:inherit}
label,input,select{display:block;width:100%}input,select{margin:5px 0 16px}button{cursor:pointer}
button.primary{background:#6be6ce;color:#081825;font-weight:600;margin-top:12px;width:100%}button:disabled{opacity:.55}
pre{overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;max-height:62vh;color:#cbdbef}details{margin-top:14px}
summary{cursor:pointer;color:#84c8ff}code{display:block;overflow-wrap:anywhere;margin:10px 0;color:#f4d38c}
@media(max-width:760px){main{grid-template-columns:1fr}article,aside{min-width:0}}
</style>
<header><strong>◉ TraceGraph / 06</strong><section><span id="health" role="status">正在核验连接</span>
<button id="clear">清空会话内容</button></section></header>
<h1>调查网关</h1><p id="scope">仅显示当前证书可访问的案件和操作。</p>
<main><aside><label>调查操作<select id="method"></select></label>
<label id="query">检索词或事件编号<input id="term" maxlength="1024" autocomplete="off"></label>
<label>案件口令<input id="pass" type="password" autocomplete="off" maxlength="1024"></label>
<details id="sso"><summary>单点登录</summary><p>先申请挑战，再将签发的断言填入下方。每次请求使用新的挑战。</p>
<button id="challenge">申请挑战</button><code id="nonce"></code>
<label>身份断言<input id="assertion" type="password" autocomplete="off"></label></details>
<button id="go" class="primary" disabled>执行查询</button></aside>
<article><section><b>查询结果</b><span id="state" role="status">等待查询</span></section>
<pre id="output">数据只显示在本页。离开工位前请清空内容。</pre></article></main>
<script nonce="@nonce">
"use strict";
const by=id=>document.getElementById(id);
let generation=0, running=false;
function clearPage(){generation++;for(const id of ['term','pass','assertion'])by(id).value='';
 for(const id of ['nonce','output','state'])by(id).textContent='';}
by('clear').onclick=clearPage;
window.addEventListener('pagehide',clearPage);
async function request(path,packet){
 const response=await fetch(path,{method:packet?'POST':'GET',mode:'same-origin',redirect:'error',
 cache:'no-store',headers:{'Content-Type':'application/json'},body:packet?JSON.stringify(packet):undefined});
 if(!response.ok)throw Error();return response.json();
}
const labels={search:'事件检索',trace:'回溯事件',tasks:'任务列表',notes:'协作笔记'};
async function start(){
 try{const meta=await request('/v1/session');
 by('scope').textContent=[meta.tenant,meta.case_id,meta.user].join('  /  ')+' · 本节点每分钟上限 '+meta.rpm+' 次';
 for(const m of meta.methods)if(Object.hasOwn(labels,m))by('method').add(new Option(labels[m],m));
 by('sso').hidden=!meta.sso;by('challenge').hidden=!meta.broker;
 by('go').disabled=!by('method').value;by('method').onchange();
 by('health').textContent=(await request('/health')).ok?'● 网关就绪':'状态未知';
 }catch{by('health').textContent='服务不可用';by('go').disabled=true;}
}
by('method').onchange=()=>{by('query').hidden=!['trace','search'].includes(by('method').value)};
by('challenge').onclick=async()=>{
 const n=generation;by('nonce').textContent='';
 try{const v=await request('/v1/challenge',{});if(n===generation)by('nonce').textContent=v.nonce;}
 catch{if(n===generation)by('state').textContent='未取得挑战';}
};
by('go').onclick=async()=>{
 if(running)return;
 const n=generation,m=by('method').value,text=by('term').value;
 const data={password:by('pass').value,params:m==='search'?{text,limit:50}:m==='trace'?{seed:text,max_events:100}:{}};
 if(by('assertion').value)data.assertion=by('assertion').value;
 if(by('nonce').textContent)data.nonce=by('nonce').textContent;
 by('pass').value=by('assertion').value=by('nonce').textContent=by('output').textContent='';
 by('state').textContent='正在查询';by('go').disabled=running=true;
 try{const result=await request('/v1/'+m,data);
 if(n===generation){by('output').textContent=JSON.stringify(result.result,null,2);by('state').textContent='已完成';}}
 catch{if(n===generation)by('state').textContent='请求未完成，请核对身份、范围与配额';}
 finally{by('go').disabled=running=false;}
};
start();
</script></html>"""
