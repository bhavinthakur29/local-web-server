"""HTML for the login page and folder listing. Pure functions: data in, string out."""

from __future__ import annotations

import html
import urllib.parse
from typing import List, NamedTuple, Optional, Sequence


class Row(NamedTuple):
    name: str
    is_dir: bool
    mtime: str
    size: str


def format_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


_BASE_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
:root{color-scheme:dark}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0f1117;color:#e2e8f0;
  padding:20px 16px;max-width:900px;margin:0 auto;line-height:1.4}
a{color:#4f8ef7;text-decoration:none}a:hover{text-decoration:underline}
button,.btn{font:inherit;cursor:pointer;border:0;border-radius:8px;padding:10px 16px;background:#4f8ef7;color:#fff;font-weight:600;display:inline-block}
button:hover,.btn:hover{background:#3b7de8}
button.ghost{background:transparent;color:#94a3b8;border:1px solid #2a2d3a;padding:6px 12px;font-weight:500}
button.ghost:hover{background:#1a1d27}
"""

_LOGIN_CSS = """
body{min-height:100vh;display:flex;align-items:center;justify-content:center}
.card{background:#1a1d27;border:1px solid #2a2d3a;border-radius:12px;padding:28px;width:100%;max-width:360px}
h1{font-size:1.1rem;margin-bottom:8px}
p{color:#94a3b8;font-size:.9rem;margin-bottom:20px}
label{display:block;font-size:.75rem;color:#64748b;margin-bottom:6px}
input{width:100%;padding:12px;border-radius:8px;border:1px solid #2a2d3a;background:#0f1117;color:#e2e8f0;font-size:1rem}
.card button{margin-top:16px;width:100%}
.error{color:#ef4444;font-size:.85rem;margin:-8px 0 14px}
"""

_LIST_CSS = """
header{display:flex;gap:12px;align-items:center;justify-content:space-between;margin-bottom:18px}
.crumbs{font-size:1rem;font-weight:600;color:#94a3b8;word-break:break-all}
.crumbs a{color:#e2e8f0}
.panel{background:#1a1d27;border:1px solid #2a2d3a;border-radius:12px;padding:16px;margin-bottom:20px}
.drop{border:2px dashed #2a2d3a;border-radius:10px;padding:22px 12px;text-align:center;color:#94a3b8}
.drop.over{border-color:#4f8ef7;background:#141a2b}
.drop p{margin-bottom:12px}
.drop small{display:block;margin-top:10px;color:#64748b}
.note{color:#64748b;font-size:.85rem;margin-bottom:16px}
#queue{list-style:none;margin-top:12px}
#queue li{padding:8px 0;border-top:1px solid #232634;font-size:.9rem;word-break:break-all}
#queue .bar{height:6px;background:#0f1117;border-radius:3px;margin-top:6px;overflow:hidden}
#queue .fill{height:100%;width:0;background:#4f8ef7;transition:width .15s}
#queue li.ok .fill{background:#22c55e}
#queue li.err .fill{background:#ef4444}
#queue li.err small{color:#ef4444}
#queue small{color:#64748b}
table{width:100%;border-collapse:collapse;font-size:.92rem}
th{text-align:left;color:#64748b;font-weight:500;font-size:.72rem;letter-spacing:.05em;text-transform:uppercase;padding:6px 10px;border-bottom:1px solid #1e2333}
td{padding:10px;border-bottom:1px solid #1a1d27;white-space:nowrap}
td.n{white-space:normal;word-break:break-all;width:100%}
td.s,th.s{text-align:right}
td.d{width:1%}
td.d a,.act{display:inline-block;padding:2px 8px;font-size:1rem;line-height:1.4}
.act{background:transparent;border:0;border-radius:6px;color:#94a3b8;font-weight:400}
.act:hover{background:#232634;color:#e2e8f0}
.act.del:hover{color:#ef4444}
tr:hover td{background:#1a1d27}
@media (max-width:560px){.m{display:none}}
"""

_MODIFY_JS = """
(function(){
var table=document.querySelector('table');if(!table)return;
function done(x){if(x.status===200){location.reload();}
 else if(x.status===401){alert('Session expired - reload the page and sign in again');}
 else{alert((x.responseText||('Error '+x.status)).replace(/\\s+$/,'').slice(0,200));}}
function call(x,body){x.onerror=function(){alert('Network error');};x.onload=function(){done(x);};x.send(body);}
table.addEventListener('click',function(e){
 var b=e.target.closest?e.target.closest('button[data-act]'):null;if(!b)return;
 var name=b.getAttribute('data-name'),act=b.getAttribute('data-act'),x=new XMLHttpRequest();
 if(act==='delete'){
  if(!confirm('Delete "'+name+'"? This cannot be undone.'))return;
  x.open('DELETE',location.pathname+encodeURIComponent(name));call(x);
 }else if(act==='rename'){
  var n=prompt('New name for "'+name+'"',name);if(n===null)return;n=n.trim();if(!n||n===name)return;
  x.open('POST','/__rename');x.setRequestHeader('Content-Type','application/x-www-form-urlencoded');
  call(x,'path='+encodeURIComponent(location.pathname+encodeURIComponent(name))+'&name='+encodeURIComponent(n));
 }
});
})();
"""

_UPLOAD_JS = """
(function(){
var up=document.getElementById('up');if(!up)return;
var max=Number(up.getAttribute('data-max'))||0;
var drop=document.getElementById('drop'),pick=document.getElementById('pick'),list=document.getElementById('queue');
var pending=[],running=false,ok=0,bad=0;
function fmt(n){var u=['B','KB','MB','GB'],i=0;while(n>=1024&&i<3){n/=1024;i++;}return (i?n.toFixed(1):n)+' '+u[i];}
function row(name){var li=document.createElement('li'),s=document.createElement('span'),bar=document.createElement('div'),fill=document.createElement('div'),msg=document.createElement('small');
 s.textContent=name;bar.className='bar';fill.className='fill';bar.appendChild(fill);li.appendChild(s);li.appendChild(bar);li.appendChild(msg);list.appendChild(li);return{li:li,fill:fill,msg:msg};}
function fail(r,t){r.li.className='err';r.msg.textContent=t;r.fill.style.width='100%';bad++;}
function finish(){if(!ok&&!bad)return;if(!bad){setTimeout(function(){location.reload();},600);return;}
 if(ok&&!document.getElementById('refresh')){var b=document.createElement('button');b.id='refresh';b.textContent='Refresh list';b.onclick=function(){location.reload();};list.parentNode.appendChild(b);}}
function send(job,done){var x=new XMLHttpRequest();x.open('PUT',location.pathname+encodeURIComponent(job.file.name));
 x.setRequestHeader('Content-Type','application/octet-stream');
 x.upload.onprogress=function(e){if(e.lengthComputable)job.r.fill.style.width=(100*e.loaded/e.total)+'%';};
 x.onload=function(){if(x.status===201){var n=job.file.name;try{n=JSON.parse(x.responseText).name||n;}catch(e){}
   job.r.li.className='ok';job.r.fill.style.width='100%';job.r.msg.textContent=n===job.file.name?'Uploaded':'Saved as '+n;ok++;}
  else if(x.status===401){fail(job.r,'Session expired - reload the page and sign in again');}
  else{fail(job.r,(x.responseText||('Error '+x.status)).slice(0,200));}done();};
 x.onerror=function(){fail(job.r,'Network error');done();};
 x.send(job.file);}
function run(){if(running)return;var job=pending.shift();if(!job){finish();return;}running=true;send(job,function(){running=false;run();});}
function add(files){for(var i=0;i<files.length;i++){var f=files[i],r=row(f.name);
 if(max&&f.size>max){fail(r,'Too large (limit '+fmt(max)+')');continue;}pending.push({file:f,r:r});}run();}
pick.addEventListener('change',function(){add(pick.files);pick.value='';});
['dragenter','dragover'].forEach(function(t){drop.addEventListener(t,function(e){e.preventDefault();drop.classList.add('over');});});
['dragleave','drop'].forEach(function(t){drop.addEventListener(t,function(e){e.preventDefault();drop.classList.remove('over');});});
drop.addEventListener('drop',function(e){var items=e.dataTransfer.items,files=[];
 if(items&&items.length&&items[0].webkitGetAsEntry){for(var i=0;i<items.length;i++){var en=items[i].webkitGetAsEntry();
  if(en&&en.isDirectory){fail(row(en.name),'Folders are not supported - upload files only');}else{var f=items[i].getAsFile();if(f)files.push(f);}}}
 else{files=e.dataTransfer.files;}add(files);});
window.addEventListener('dragover',function(e){e.preventDefault();});
window.addEventListener('drop',function(e){e.preventDefault();});
})();
"""


def _page(title: str, nonce: str, css: str, body: str, script: str = "") -> str:
    script_tag = f'<script nonce="{nonce}">{script}</script>' if script else ""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<link rel="icon" href="data:,">'  # stops the browser requesting /favicon.ico on every page
        f"<title>{html.escape(title)}</title>"
        f'<style nonce="{nonce}">{_BASE_CSS}{css}</style></head><body>{body}{script_tag}</body></html>'
    )


def csp(nonce: str, scripts: bool) -> str:
    script = f"script-src 'nonce-{nonce}'; connect-src 'self'; " if scripts else ""
    return (
        f"default-src 'none'; style-src 'nonce-{nonce}'; {script}"
        "img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )


def login_page(nonce: str, error: str = "", next_path: str = "/") -> str:
    err = f'<p class="error">{html.escape(error)}</p>' if error else ""
    body = (
        '<div class="card"><h1>Access required</h1>'
        "<p>Enter the passcode shown in TekServe Local to continue.</p>"
        '<form method="post" action="/__login">'
        '<label for="pc">Passcode</label>'
        '<input id="pc" name="passcode" type="password" autocomplete="current-password" required autofocus>'
        f'<input type="hidden" name="next" value="{html.escape(next_path, quote=True)}">'
        f'{err}<button type="submit">Continue</button></form></div>'
    )
    return _page("Access required", nonce, _LOGIN_CSS, body)


def listing_page(
    nonce: str,
    parts: Sequence[str],
    rows: List[Row],
    uploads_enabled: bool,
    max_upload_bytes: int,
    modify_enabled: bool = False,
) -> str:
    crumbs = ['<a href="/">Home</a>']
    for i, part in enumerate(parts):
        href = "/" + "/".join(urllib.parse.quote(p, safe="") for p in parts[: i + 1]) + "/"
        crumbs.append(f'<a href="{href}">{html.escape(part)}</a>')
    title = "Index of /" + "/".join(parts) + ("/" if parts else "")

    trs = []
    if parts:
        trs.append('<tr><td class="n"><a href="../">../</a></td><td class="m">&mdash;</td><td class="s">&mdash;</td><td class="d"></td></tr>')
    for r in rows:
        href = urllib.parse.quote(r.name, safe="") + ("/" if r.is_dir else "")
        label = html.escape(r.name + ("/" if r.is_dir else ""))
        dl = "" if r.is_dir else f'<a href="{href}?download=1" aria-label="Download {html.escape(r.name, quote=True)}">&darr;</a>'
        if modify_enabled:
            attr = html.escape(r.name, quote=True)
            dl += (
                f'<button type="button" class="act" data-act="rename" data-name="{attr}" '
                f'title="Rename" aria-label="Rename {attr}">&#9998;</button>'
                f'<button type="button" class="act del" data-act="delete" data-name="{attr}" '
                f'title="Delete" aria-label="Delete {attr}">&#10005;</button>'
            )
        trs.append(
            f'<tr><td class="n"><a href="{href}">{label}</a></td>'
            f'<td class="m">{r.mtime}</td><td class="s">{r.size}</td><td class="d">{dl}</td></tr>'
        )
    if not rows:
        trs.append('<tr><td class="n" colspan="4">This folder is empty.</td></tr>')

    if uploads_enabled:
        limit = f"Up to {format_size(max_upload_bytes)} per file" if max_upload_bytes else "No size limit"
        panel = (
            f'<section id="up" class="panel" data-max="{max_upload_bytes}">'
            '<div id="drop" class="drop"><p>Drop files here to upload to this folder</p>'
            '<label class="btn">Choose files<input id="pick" type="file" multiple hidden></label>'
            f"<small>{limit}</small></div><ul id=\"queue\"></ul></section>"
        )
        script = _UPLOAD_JS
    else:
        panel = '<p class="note">Read-only: uploads are disabled on this server.</p>'
        script = ""

    body = (
        f'<header><nav class="crumbs">{" / ".join(crumbs)}</nav>'
        '<form method="post" action="/__logout"><button class="ghost" type="submit">Sign out</button></form></header>'
        f"{panel}"
        '<table><thead><tr><th>Name</th><th class="m">Modified</th><th class="s">Size</th><th></th></tr></thead>'
        f'<tbody>{"".join(trs)}</tbody></table>'
    )
    if modify_enabled:
        script += _MODIFY_JS
    return _page(title, nonce, _LIST_CSS, body, script)
