"""The dashboard's Journeys view: a playable map of the project's user journeys, drawn in plain SVG by the page's own
script from the steps as JSON (data), with no library.

The canvas fills the view: drag pans it, the wheel, a pinch and the − and + buttons zoom it, and Fit shows the whole
tree. Each branch opens and closes at the step it leaves at. A click on a step opens its side panel (a bottom sheet on a
phone): what the user does and what the screen shows, each check green or red with its last run, the step's open cards,
its last check, walk and look, its kept screenshots, and Open in Colony Local, signed in at that step. Walk mode steps
through one journey screen by screen, with Next, Back and the arrow keys. Step ids stay out of the map and show only
in a panel. The view keeps its pan, zoom, open branches, panel and walk when the page's refresh swaps the body in.

Three directions draw the same map, for the person's pick (card #4514), switched on the view's bar and remembered in
the browser: Line, a transit line with a station per step; Cards, a glass card per step with a pip per check; and
Rings, a ring per step split by its checks, with a minimap. Python 3.11+ standard library only.
"""
from __future__ import annotations

import html
import json
import urllib.parse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from colony.dashboard import Spot, Trail

DIRECTIONS = (("line", "Line"), ("cards", "Cards"), ("rings", "Rings"))  # the looks the bar switches, the first default


def shot_url(step_id: str, name: str) -> str:
    return "/journeys/shot?" + urllib.parse.urlencode({"step": step_id, "name": name})


def step_data(spot: Spot, colour_words: dict[str, str], repo: str) -> dict:
    """One step as the script reads it: everything its node, panel and slide show."""
    return {"id": spot.id, "name": spot.name or spot.id, "colour": spot.colour,
            "words": colour_words.get(spot.colour, spot.colour), "checks": spot.checks, "commit": spot.commit,
            "at": spot.at, "walk": spot.walk, "look": spot.look, "link": spot.link, "why": spot.why,
            "output": spot.output, "does": spot.does, "shows": spot.shows, "proofs": spot.proofs,
            "cards": [{"n": n, "url": f"https://github.com/{repo}/issues/{n}" if repo else ""} for n in spot.cards],
            "shots": [shot_url(spot.id, name) for name in spot.shots], "goes": spot.goes}


def data(trees: list[Trail], colour_words: dict[str, str], repo: str) -> dict:
    """The map as the script draws it: each journey with its steps' ids in walk order, a branch with the step it
    leaves at and returns to, and each step by id."""
    journeys, steps = [], {}
    for trail in trees:
        for one in [trail, *(b for branches in trail.branches.values() for b in branches)]:
            journeys.append({"name": one.name, "leaves_at": one.leaves_at, "returns_to": one.returns_to,
                             "steps": [s.id for s in one.spots]})
            steps.update({s.id: step_data(s, colour_words, repo) for s in one.spots})
    return {"journeys": journeys, "steps": steps}


def script_json(found: dict) -> str:
    """JSON safe inside a <script> element: no `<` can close it."""
    return json.dumps(found, separators=(",", ":")).replace("<", "\\u003c")


def html_of(trees: list[Trail], note: str, colour_words: dict[str, str], repo: str) -> str:
    """The Journeys view: its bar with the count of steps by colour, the direction switch, Walk and the zoom
    controls; the canvas and the panel the script fills; and what each colour means."""
    e = html.escape
    if note:
        return f'<section class="box" id="journeys"><h2>Journeys</h2><div class="empty">{e(note)}.</div></section>'
    found = data(trees, colour_words, repo)
    counted = {c: sum(s["colour"] == c for s in found["steps"].values()) for c in colour_words}
    count = " · ".join(f"{n} {colour}" for colour, n in counted.items() if n)
    picks = "".join(f'<button type="button" data-jdir="{key}" aria-pressed="false">{word}</button>'
                    for key, word in DIRECTIONS)
    legend = "".join(f'<span><i class="c-{c}"></i>{e(words)}</span>' for c, words in colour_words.items())
    return (f'<section class="box jv" id="journeys"><div class="jv-bar"><h2>Journeys <span class="n">· '
            f'{len(found["steps"])} steps · {e(count)}</span></h2><span class="spacer"></span>'
            f'<div class="jv-dirs" role="group" aria-label="Direction">{picks}</div>'
            '<button class="mini jv-walk" type="button" data-jgo="walk">&#9654; Walk</button>'
            '<div class="jv-zoom" role="group" aria-label="Zoom"><button class="mini" type="button" data-jgo="out" '
            'title="Zoom out" aria-label="Zoom out">&#8722;</button><button class="mini" type="button" data-jgo="in" '
            'title="Zoom in" aria-label="Zoom in">+</button><button class="mini" type="button" data-jgo="fit" '
            'title="Fit the whole tree">Fit</button></div></div>'
            '<div class="jv-stage" tabindex="0" aria-label="Journey map: drag to move, scroll or pinch to zoom">'
            '<svg class="jv-svg" role="img" aria-label="The journey map"></svg>'
            '<canvas class="jv-mini" width="132" height="132" aria-hidden="true"></canvas>'
            '<aside class="jv-panel glass" aria-live="polite"></aside></div>'
            f'<div class="legend j-legend">{legend}<span>A click on a step opens it</span></div>'
            f'<script type="application/json" id="j-data">{script_json(found)}</script></section>')


STYLE = """
.c-green{--c:var(--success)}.c-red{--c:var(--danger)}.c-unstable{--c:var(--warning)}.c-grey{--c:var(--grey)}
.c-planned{--c:var(--ink-faint)}.j-legend i{background:var(--c)}
.jv{padding:12px 12px 10px;display:flex;flex-direction:column;gap:8px}
.jv-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.jv-bar h2{margin:0}.jv-bar .spacer{flex:1}
.jv-dirs,.jv-zoom{display:inline-flex;gap:2px;padding:2px;border-radius:var(--radius-full);
background:var(--surface-content);box-shadow:inset 0 0 0 1px var(--glass-edge)}
.jv-dirs button{font:inherit;font-size:12px;border:0;background:none;color:var(--ink-muted);padding:3px 11px;
border-radius:var(--radius-full);cursor:pointer}
.jv-dirs button[aria-pressed="true"]{background:var(--surface-raised);color:var(--ink);box-shadow:var(--elev-1)}
.jv-zoom .mini{box-shadow:none;min-width:30px}.jv-walk{font-weight:600}
.jv-stage{position:relative;height:clamp(460px,calc(100svh - 190px),1100px);border-radius:var(--radius-md);
overflow:hidden;touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none;
background:radial-gradient(circle at 1px 1px,var(--line-subtle) 1px,transparent 1.5px) 0 0/var(--dot,24px) var(--dot,24px),
color-mix(in oklch,var(--surface) 40%,transparent);box-shadow:inset 0 0 0 1px var(--glass-edge)}
.jv-stage.drag{cursor:grabbing}.jv-stage:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
.jv-svg{position:absolute;inset:0;width:100%;height:100%;display:block}
.jv-svg text{font:12.5px var(--font-body);fill:var(--ink)}.jv-svg .sub{font-size:11px;fill:var(--ink-muted)}
.jv-svg .lane-name{font-size:10.5px;font-weight:700;letter-spacing:.08em;fill:var(--ink-faint);text-transform:uppercase}
.jv-svg .node{cursor:pointer}.jv-svg .node:focus{outline:none}
.jv-svg .halo{fill:none;stroke:var(--ink);stroke-width:2;opacity:0}.jv-svg .node.on .halo{opacity:1}
.jv-svg .node:hover .halo,.jv-svg .node:focus-visible .halo{opacity:.45}
.jv-svg .tog{cursor:pointer}.jv-svg .tog circle{fill:var(--surface-raised);stroke:var(--line);stroke-width:1.5}
.jv-svg .tog text{font-size:13px;font-weight:700;fill:var(--ink-muted);text-anchor:middle;dominant-baseline:central}
.jv-svg .stub rect{fill:var(--surface-content);stroke:var(--line);stroke-dasharray:4 3}
.jv-mini{position:absolute;left:10px;bottom:10px;width:132px;height:132px;border-radius:12px;display:none;
background:var(--surface-content);box-shadow:inset 0 0 0 1px var(--glass-edge),var(--elev-1);cursor:pointer}
.jv[data-dir="rings"] .jv-mini{display:block}
.jv[data-dir="rings"] .jv-stage{--dot:18px}
.jv-panel{position:absolute;top:10px;right:10px;bottom:10px;width:min(372px,calc(100% - 20px));border-radius:16px;
padding:14px 16px 16px;overflow:auto;transform:translateX(calc(100% + 24px));transition:transform .28s var(--ease-out);
cursor:auto;user-select:text;-webkit-user-select:text;display:flex;flex-direction:column;gap:12px;z-index:2}
.jv-panel.open{transform:none}
.jp-head{display:flex;align-items:flex-start;gap:8px}.jp-head h3{margin:0;font:600 18px/1.25 var(--font-display);flex:1}
.jp-x{border:0;background:var(--surface-raised);color:var(--ink-muted);width:28px;height:28px;border-radius:50%;
cursor:pointer;font-size:16px;flex:none;box-shadow:inset 0 0 0 1px var(--glass-edge)}
.jp-pill{display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--ink-muted)}
.jp-pill i,.jp-check i,.jw-cap i{width:9px;height:9px;border-radius:50%;background:var(--c);flex:none;display:inline-block}
.jp-go{display:flex;gap:8px;flex-wrap:wrap}
.jp-open{display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border-radius:var(--radius-full);font-weight:600;
font-size:13px;background:var(--ink);color:var(--page)}.jp-open:hover{text-decoration:none;opacity:.9}
a.jp-open[target="_blank"]:hover::after{content:none}
.jp-ghost{font:inherit;font-size:13px;padding:8px 14px;border-radius:var(--radius-full);border:0;cursor:pointer;
background:var(--surface-raised);color:var(--ink);box-shadow:inset 0 0 0 1px var(--glass-edge)}
.jp-why{font-size:12px;color:var(--ink-faint)}
.jp-shot{display:block;width:100%;aspect-ratio:16/10;object-fit:cover;object-position:top;border-radius:10px;
background:var(--surface-muted);box-shadow:inset 0 0 0 1px var(--glass-edge);cursor:zoom-in}
.jp-noshot{display:grid;place-items:center;aspect-ratio:16/10;border-radius:10px;font-size:12px;color:var(--ink-faint);
border:1px dashed var(--line);text-align:center;padding:12px}
.jp-thumbs{display:flex;gap:6px;margin-top:6px}.jp-thumbs img{width:52px;height:34px;object-fit:cover;object-position:top;
border-radius:6px;cursor:pointer;opacity:.6;box-shadow:inset 0 0 0 1px var(--glass-edge)}.jp-thumbs img.on{opacity:1;
outline:2px solid var(--ink);outline-offset:1px}
.jp-sec h4{margin:0 0 6px;font-size:11px;letter-spacing:.07em;text-transform:uppercase;color:var(--ink-faint)}
.jp-sec p{margin:0 0 6px;font-size:13px}.jp-sec p b{font-weight:600;color:var(--ink-muted);font-size:12px;display:block}
.jp-check{display:grid;grid-template-columns:auto 1fr;gap:2px 8px;align-items:baseline;padding:6px 0;
border-top:1px solid var(--line-subtle);font-size:13px}.jp-check i{transform:translateY(1px)}
.jp-check small{grid-column:2;color:var(--ink-faint);font-size:11.5px}
.jp-cards{display:flex;gap:6px;flex-wrap:wrap}.jp-cards a{font-size:12px;padding:2px 9px;border-radius:var(--radius-full);
background:var(--surface-raised);box-shadow:inset 0 0 0 1px var(--glass-edge)}
.jp-times{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;font-size:12.5px;margin:0}
.jp-times dt{color:var(--ink-faint)}.jp-times dd{margin:0}
.jp-id{font:11px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--ink-faint);overflow-wrap:anywhere}
.jw{position:fixed;inset:0;z-index:50;display:flex;flex-direction:column;background:var(--mesh),var(--page-light),var(--page);
color:var(--ink)}
.jw-top{display:flex;align-items:center;gap:10px;padding:12px 18px;flex-wrap:wrap}
.jw-top b{font:600 16px var(--font-display)}.jw-top select{font:inherit;font-size:13px;padding:4px 8px;border-radius:8px;
background:var(--surface-raised);color:var(--ink);border:1px solid var(--line)}
.jw-top .spacer{flex:1}.jw-count{font-size:12px;color:var(--ink-muted);font-variant-numeric:tabular-nums}
.jw-main{flex:1;min-height:0;display:grid;place-items:center;padding:0 18px}
.jw-frame{max-width:min(1100px,100%);max-height:100%;display:flex;flex-direction:column;gap:12px;align-items:center;
min-height:0;width:100%}
.jw-frame img{max-width:100%;max-height:calc(100svh - 250px);border-radius:14px;box-shadow:var(--elev-2);
background:var(--surface)}
.jw-none{width:min(720px,100%);aspect-ratio:16/10;display:grid;place-items:center;text-align:center;padding:24px;
border-radius:16px;border:1px dashed var(--line);color:var(--ink-muted);font-size:14px;max-height:calc(100svh - 250px)}
.jw-cap{display:flex;align-items:center;gap:8px;font-size:15px}.jw-cap h3{margin:0;font:600 22px var(--font-display)}
.jw-cap span{font-size:13px;color:var(--ink-muted)}
.jw-does{margin:0;font-size:13px;color:var(--ink-muted);text-align:center;max-width:640px}
.jw-foot{display:flex;align-items:center;justify-content:center;gap:12px;padding:14px 18px 20px}
.jw-foot button{font:inherit;font-size:14px;padding:9px 18px;border-radius:var(--radius-full);border:0;cursor:pointer;
background:var(--surface-raised);color:var(--ink);box-shadow:inset 0 0 0 1px var(--glass-edge),var(--elev-1)}
.jw-foot button.next{background:var(--ink);color:var(--page);font-weight:600}.jw-foot button:disabled{opacity:.35;cursor:default}
.jw-dots{display:flex;gap:5px;flex-wrap:wrap;max-width:50vw;justify-content:center}
.jw-dots i{width:9px;height:9px;border-radius:50%;background:var(--c);opacity:.35;cursor:pointer}
.jw-dots i.on{opacity:1;transform:scale(1.35)}
@media (max-width:700px){.jv-stage{height:calc(100svh - 150px)}
.jv[data-dir="rings"] .jv-mini{display:none}
.jv-panel{top:auto;left:0;right:0;bottom:0;width:auto;max-height:62%;border-radius:18px 18px 0 0;
transform:translateY(calc(100% + 24px))}.jv-panel.open{transform:none}
.jw-dots{display:none}.jw-frame img,.jw-none{max-height:calc(100svh - 270px)}}
"""

SCRIPT = r"""
(function(){
var NS='http://www.w3.org/2000/svg';
var S={dir:'line',closed:{},sel:null,t:null,walk:null,shot:{}};
try{var d0=localStorage.getItem('colony-jdir');if(d0==='line'||d0==='cards'||d0==='rings')S.dir=d0}catch(e){}
var D=null,L=null;
function el(tag,attrs,kids){var n=document.createElement(tag);for(var k in attrs||{}){if(k==='text')n.textContent=attrs[k];
else if(attrs[k]!=null&&attrs[k]!==false)n.setAttribute(k,attrs[k])}(kids||[]).forEach(function(c){if(c)n.appendChild(c)});return n}
function sv(tag,attrs,kids){var n=document.createElementNS(NS,tag);for(var k in attrs||{}){if(k==='text')n.textContent=attrs[k];
else if(attrs[k]!=null)n.setAttribute(k,attrs[k])}(kids||[]).forEach(function(c){if(c)n.appendChild(c)});return n}
function human(name){var s=String(name||'').replace(/[-_]+/g,' ');return s.charAt(0).toUpperCase()+s.slice(1)}
function day(at){if(!at)return'';var d=new Date(at*1000);return d.toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}
function cut(s,n){s=String(s);return s.length>n?s.slice(0,n-1)+'…':s}
function css(name){return getComputedStyle(document.documentElement).getPropertyValue(name).trim()}
function col(c){return{green:'var(--success)',red:'var(--danger)',unstable:'var(--warning)',grey:'var(--grey)',planned:'var(--ink-faint)'}[c]||'var(--grey)'}
function res(r){return r==='pass'?'var(--success)':r==='fail'?'var(--danger)':'var(--grey)'}
var LOOK={line:{G:58,C:300,w:190},cards:{G:72,C:330,w:196},rings:{G:66,C:300,w:180}};
function root(){return document.getElementById('journeys')}
function parse(text){var d=JSON.parse(text);d.trunks=d.journeys.filter(function(j){return!j.leaves_at&&!j.returns_to});
d.branches=d.journeys.filter(function(j){return j.leaves_at||j.returns_to});return d}
function layout(){var lk=LOOK[S.dir],G=lk.G,C=lk.C,pos={},lanes=[],togs=[],stubs=[],x0=0,maxY=0;
var min={};
function trunk(j){var y=0,side=0;j.steps.forEach(function(id){y=Math.max(y,min[id]||0);pos[id]={x:x0,y:y,j:j.name,trunk:true};
D.branches.filter(function(b){return b.leaves_at===id}).forEach(function(b){var sx=x0+(side%2?-C:C);side++;
togs.push({b:b.name,x:x0+(sx>x0?C*.5:-C*.5),y:y+G*.5,open:!S.closed[b.name],from:id});
if(S.closed[b.name]){stubs.push({b:b,x:sx,y:y+G});if(b.returns_to)min[b.returns_to]=Math.max(min[b.returns_to]||0,y+G*2);return}
var by=y+G;b.steps.forEach(function(sid){pos[sid]={x:sx,y:by,j:b.name};by+=G});
lanes.push({b:b,x:sx,y0:y+G,y1:by-G,ids:b.steps});if(b.returns_to)min[b.returns_to]=Math.max(min[b.returns_to]||0,by)});
maxY=Math.max(maxY,y);y+=G});lanes.push({b:j,x:x0,y0:0,y1:y-G,trunk:true,ids:j.steps});x0+=C*3}
D.trunks.forEach(trunk);
D.branches.filter(function(b){return!pos[b.leaves_at]&&!b.steps.some(function(s){return pos[s]})}).forEach(function(b){
var y=0;b.steps.forEach(function(sid){pos[sid]={x:x0,y:y,j:b.name};y+=G});lanes.push({b:b,x:x0,y0:0,y1:y-G,ids:b.steps});x0+=C*2});
var near={};lanes.forEach(function(l){for(var i=1;i<l.ids.length;i++)near[l.ids[i-1]+'>'+l.ids[i]]=1});
var edges=[];Object.keys(pos).forEach(function(id){var s=D.steps[id];(s.goes||[]).forEach(function(g){
if(pos[g]&&!near[id+'>'+g])edges.push({a:id,b:g})})});
D.branches.forEach(function(b){var f=b.steps[0],l=b.steps[b.steps.length-1];
if(pos[b.leaves_at]&&pos[f]&&!edges.some(function(e){return e.a===b.leaves_at&&e.b===f}))edges.push({a:b.leaves_at,b:f,leave:1});
if(b.returns_to&&pos[l]&&pos[b.returns_to]&&!edges.some(function(e){return e.a===l&&e.b===b.returns_to}))edges.push({a:l,b:b.returns_to,back:1})});
var xs=[],ys=[];Object.keys(pos).forEach(function(k){xs.push(pos[k].x);ys.push(pos[k].y)});
stubs.forEach(function(s){xs.push(s.x);ys.push(s.y)});
return{pos:pos,edges:edges,lanes:lanes,togs:togs,stubs:stubs,box:{x0:Math.min.apply(0,xs),x1:Math.max.apply(0,xs),
y0:Math.min.apply(0,ys),y1:Math.max.apply(0,ys)}}}
function stage(){return root().querySelector('.jv-stage')}
function size(){var r=stage().getBoundingClientRect();return{w:r.width,h:r.height}}
function phone(){return size().w<=700}
function cw(){return phone()?128:LOOK.cards.w}
function names(){return phone()?13:26}
// Columns keep the gap on screen that their labels or cards need, however far the map zooms out: x scales by KX.
// A phone spreads them less as it zooms in, so both columns' labels stay on its narrow screen.
function KX(){var gap=S.dir==='cards'?cw()+(phone()?12:30):S.dir==='rings'?(phone()?100:250):(phone()?100:150);
return Math.max(S.t.k*(phone()?.6:1),gap/LOOK[S.dir].C)}
function fit(){var z=size(),b=L.box,pad=phone()?40:56,open=S.sel&&!phone()?390:0;
var k=Math.max(.18,Math.min(1.15,(z.h-2*pad)/Math.max(1,b.y1-b.y0)));S.t={k:k,x:0,y:z.h/2-(b.y0+b.y1)/2*k};
S.t.x=(z.w-open)/2-(b.x0+b.x1)/2*KX();draw()}
function P(id){var p=L.pos[id];return{x:S.t.x+p.x*KX(),y:S.t.y+p.y*S.t.k}}
function Q(x,y){return{x:S.t.x+x*KX(),y:S.t.y+y*S.t.k}}
function edgePath(e,bow){var a=P(e.a),b=P(e.b),pa=L.pos[e.a],pb=L.pos[e.b];
if(pa.x===pb.x){var rows=Math.abs(pb.y-pa.y)/LOOK[S.dir].G;if(rows<=1.01)return{d:'M'+a.x+','+a.y+'L'+b.x+','+b.y,kind:'next'};
var side=S.dir==='line'&&!pa.trunk?-1:1,base=S.dir==='cards'?cw()/2+10:S.dir==='rings'?20:16;
var off=side*(base+(10+9*rows)*Math.min(1.4,Math.max(.6,S.t.k)));
return{d:'M'+a.x+','+a.y+'C'+(a.x+off)+','+a.y+' '+(b.x+off)+','+b.y+' '+b.x+','+b.y,kind:pb.y<pa.y?'up':'skip'}}
var my=(a.y+b.y)/2;return{d:'M'+a.x+','+a.y+'C'+a.x+','+my+' '+b.x+','+my+' '+b.x+','+b.y,kind:e.back?'back':'cross'}}
function stroke(kind,trunk,d){var st={d:d,'fill':'none','stroke-linecap':'round','stroke-linejoin':'round'};
var main=kind==='next'||kind==='cross'||kind==='back';
if(S.dir==='line'){st.stroke=trunk?'var(--ink-muted)':'var(--info)';st['stroke-width']=main?5:1.6;
if(!main){st['stroke-dasharray']=kind==='up'?'2 5':'6 5';st.opacity=.7}}
else if(S.dir==='cards'){st.stroke='var(--ink-faint)';st['stroke-width']=main?2.2:1.3;
st.opacity=main?.8:.55;if(!main)st['stroke-dasharray']='4 4'}
else{st.stroke=main?'var(--secondary)':'var(--ink-faint)';st['stroke-width']=main?3:1.3;st.opacity=main?.8:.55;
if(!main)st['stroke-dasharray']=kind==='up'?'1 5':'3 5'}
return st}
function nodeFor(id,g){var s=D.steps[id],p=P(id),k=S.t.k,on=S.sel===id,right=!L.pos[id].trunk||S.dir!=='line';
var n=sv('g',{'class':'node'+(on?' on':''),'data-step':id,tabindex:'0',role:'button','aria-label':s.name+', '+s.words,
transform:'translate('+p.x+','+p.y+')'});
if(S.dir==='line'){var big=k>.9;n.appendChild(sv('circle',{'class':'halo',r:14}));
n.appendChild(sv('circle',{r:9,fill:'var(--surface-raised)',stroke:col(s.colour),'stroke-width':4}));
n.appendChild(sv('circle',{r:3.4,fill:col(s.colour)}));
var lx=L.pos[id].trunk?-18:18,anc=L.pos[id].trunk?'end':'start';
n.appendChild(sv('text',{x:lx,y:big?-1:4,'text-anchor':anc,'font-weight':on?700:500,text:cut(s.name,names())}));
if(big)n.appendChild(sv('text',{'class':'sub',x:lx,y:13,'text-anchor':anc,text:s.words+(s.checks?' · '+s.checks+' check'+(s.checks>1?'s':''):'')}))}
else if(S.dir==='cards'){var full=k>.72,w=cw(),h=full?50:Math.max(16,Math.min(28,LOOK.cards.G*k-5));
n.appendChild(sv('rect',{'class':'halo',x:-w/2-4,y:-h/2-4,width:w+8,height:h+8,rx:14}));
n.appendChild(sv('rect',{x:-w/2,y:-h/2,width:w,height:h,rx:full?11:14,fill:'var(--surface-raised)',stroke:'var(--glass-edge)',
filter:'url(#jv-lift)'}));
n.appendChild(sv('rect',{x:-w/2,y:-h/2,width:4,height:h,rx:2,fill:col(s.colour)}));
n.appendChild(sv('text',{x:-w/2+14,y:full?-4:4.5,'font-weight':600,text:cut(s.name,phone()?14:23)}));
if(full){var px=-w/2+14;(s.proofs.length?s.proofs:[{result:''}]).slice(0,8).forEach(function(c,i){
n.appendChild(sv('rect',{x:px+i*13,y:9,width:9,height:6,rx:3,fill:res(c.result),opacity:c.how==='none'?.45:1}))});
n.appendChild(sv('text',{'class':'sub',x:w/2-10,y:15,'text-anchor':'end',text:s.words}))}
if(s.shots.length&&full)n.appendChild(sv('circle',{cx:w/2-12,cy:-h/2+12,r:3,fill:'var(--info)'}))}
else{var r=k>.8?15:12,pr=s.proofs.length?s.proofs:[{result:''}],gap=pr.length>1?.18:0,step=2*Math.PI/pr.length;
n.appendChild(sv('circle',{'class':'halo',r:r+7}));
n.appendChild(sv('circle',{r:r+3,fill:'var(--surface-raised)',filter:'url(#jv-lift)'}));
pr.forEach(function(c,i){var a0=-Math.PI/2+i*step+gap/2,a1=a0+step-gap,large=a1-a0>Math.PI?1:0;
var d=pr.length===1?'M0,'+(-r)+'A'+r+','+r+' 0 1 1 -0.01,'+(-r):'M'+r*Math.cos(a0)+','+r*Math.sin(a0)+'A'+r+','+r+' 0 '+large+' 1 '+r*Math.cos(a1)+','+r*Math.sin(a1);
n.appendChild(sv('path',{d:d,fill:'none',stroke:res(c.result),'stroke-width':4.5,'stroke-linecap':'round',opacity:c.how==='none'?.5:1}))});
n.appendChild(sv('circle',{r:r-6,fill:col(s.colour)}));
var lft=L.pos[id].trunk&&(phone()||D.trunks[0].steps.indexOf(id)%2===1);
n.appendChild(sv('text',{x:lft?-(r+12):r+12,y:k>.8?-1:4.5,'text-anchor':lft?'end':'start','font-weight':on?700:500,text:cut(s.name,names()-2)}));
if(k>.8)n.appendChild(sv('text',{'class':'sub',x:lft?-(r+12):r+12,y:13,'text-anchor':lft?'end':'start',text:s.words}))}
g.appendChild(n)}
function draw(){var svg=root().querySelector('.jv-svg');while(svg.firstChild)svg.removeChild(svg.firstChild);
var k=S.t.k;root().setAttribute('data-dir',S.dir);stage().style.backgroundPosition=S.t.x+'px '+S.t.y+'px';
stage().style.setProperty('--dot',(S.dir==='rings'?18:24)*Math.max(.6,Math.min(1.6,k))+'px');
var defs=sv('defs');var f=sv('filter',{id:'jv-lift',x:'-20%',y:'-40%',width:'140%',height:'180%'});
f.appendChild(sv('feDropShadow',{dx:0,dy:1.5,stdDeviation:2.2,'flood-opacity':.18}));defs.appendChild(f);
svg.appendChild(defs);var g=sv('g');svg.appendChild(g);
L.lanes.forEach(function(l){var a=Q(l.x,l.y0),b=Q(l.x,l.y1),top=S.dir==='cards'?(l.trunk?24:40):24;
if(S.dir==='cards'&&!l.trunk){var w=cw()+24;g.appendChild(sv('rect',{x:a.x-w/2,y:a.y-top-12,width:w,height:b.y-a.y+top+36,rx:18,
fill:'color-mix(in oklch,var(--info) 7%,transparent)',stroke:'color-mix(in oklch,var(--info) 35%,transparent)','stroke-dasharray':'5 4'}))}
var lab=human(l.b.name)+(l.trunk?'':' · '+l.b.steps.length+' steps');
g.appendChild(sv('text',{'class':'lane-name',x:a.x,y:!l.trunk&&S.dir!=='cards'?b.y+34:a.y-top,'text-anchor':'middle',text:lab}));
var ids=l.ids.filter(function(id){return L.pos[id]});if(ids.length>1)g.appendChild(sv('path',stroke('next',l.trunk,
'M'+ids.map(function(id){var p=P(id);return p.x+','+p.y}).join('L'))))});
L.edges.forEach(function(e){var p=edgePath(e);g.appendChild(sv('path',stroke(p.kind,L.pos[e.a].trunk&&L.pos[e.b].trunk,p.d)))});
L.stubs.forEach(function(s){var p=Q(s.x,s.y),t=human(s.b.name)+' · '+s.b.steps.length+' steps',w=t.length*6.6+28;
var n=sv('g',{'class':'stub tog','data-tog':s.b.name,transform:'translate('+p.x+','+p.y+')',role:'button',tabindex:'0','aria-label':'Open '+t});
n.appendChild(sv('rect',{x:-w/2,y:-14,width:w,height:28,rx:14}));
n.appendChild(sv('text',{'text-anchor':'middle',y:4.5,'class':'sub',text:t}));g.appendChild(n);
var a=P(D.branches.filter(function(b){return b.name===s.b.name})[0].leaves_at);
g.insertBefore(sv('path',{d:'M'+a.x+','+a.y+'C'+a.x+','+(a.y+p.y)/2+' '+p.x+','+(a.y+p.y)/2+' '+p.x+','+(p.y-14),fill:'none',
stroke:'var(--line)','stroke-width':2,'stroke-dasharray':'4 4'}),g.firstChild)});
Object.keys(L.pos).forEach(function(id){nodeFor(id,g)});
L.togs.forEach(function(t){var p=Q(t.x,t.y);var n=sv('g',{'class':'tog','data-tog':t.b,transform:'translate('+p.x+','+p.y+')',
role:'button',tabindex:'0','aria-label':(t.open?'Close ':'Open ')+human(t.b)});n.appendChild(sv('title',{text:(t.open?'Close ':'Open ')+human(t.b)}));
n.appendChild(sv('circle',{r:11}));n.appendChild(sv('text',{text:t.open?'−':'+'}));g.appendChild(n)});
mini()}
function mini(){var c=root().querySelector('.jv-mini');if(S.dir!=='rings'||!c.getContext)return;var x=c.getContext('2d'),W=132,b=L.box;
var dpr=window.devicePixelRatio||1;c.width=W*dpr;c.height=W*dpr;x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,W);
var m=Math.max(b.x1-b.x0+200,b.y1-b.y0+120),k=(W-16)/m,ox=8+(m-(b.x1-b.x0))/2*k-b.x0*k,oy=8+(m-(b.y1-b.y0))/2*k-b.y0*k;
var probe=document.createElement('span');root().appendChild(probe);
function cv(c2){probe.style.color=col(c2);return getComputedStyle(probe).color}
x.strokeStyle=cv('grey');x.lineWidth=1;L.edges.forEach(function(e){var a=L.pos[e.a],bb=L.pos[e.b];x.beginPath();x.moveTo(ox+a.x*k,oy+a.y*k);x.lineTo(ox+bb.x*k,oy+bb.y*k);x.stroke()});
Object.keys(L.pos).forEach(function(id){var p=L.pos[id];x.fillStyle=cv(D.steps[id].colour);x.beginPath();x.arc(ox+p.x*k,oy+p.y*k,2.6,0,7);x.fill()});
probe.remove();var z=size(),t=S.t;x.strokeStyle=css('--ink')||'#888';x.lineWidth=1.5;
x.strokeRect(ox+(-t.x/KX())*k,oy+(-t.y/t.k)*k,z.w/KX()*k,z.h/t.k*k);c._map={k:k,ox:ox,oy:oy}}
function zoomAt(f,cx,cy){var t=S.t,wx=(cx-t.x)/KX(),wy=(cy-t.y)/t.k;t.k=Math.max(.15,Math.min(3,t.k*f));
t.x=cx-wx*KX();t.y=cy-wy*t.k;draw()}
function zoomBy(f){var z=size();zoomAt(f,z.w/2,z.h/2)}
function select(id){S.sel=id;draw();panel();if(id)centre(id)}
function centre(id){var z=size(),p=P(id),open=z.w>700?390:0,mob=z.w<=700;
var tx=(z.w-open)/2,ty=mob?z.h*.22:z.h/2;if(p.x<40||p.x>z.w-open-40||p.y<40||p.y>(mob?z.h*.38:z.h-40)){S.t.x+=tx-p.x;S.t.y+=ty-p.y;draw()}}
function panel(){var box=root().querySelector('.jv-panel');while(box.firstChild)box.removeChild(box.firstChild);
var s=S.sel&&D.steps[S.sel];box.classList.toggle('open',!!s);if(!s)return;
box.appendChild(el('div',{'class':'jp-head'},[el('div',{},[el('h3',{text:s.name}),
el('span',{'class':'jp-pill c-'+s.colour},[el('i'),document.createTextNode(s.words+' · '+human(L.pos[s.id].j))])]),
el('button',{'class':'jp-x',type:'button','data-jgo':'close','aria-label':'Close',text:'×'})]));
var go=el('div',{'class':'jp-go'});
if(s.link)go.appendChild(el('a',{'class':'jp-open',href:s.link,target:'_blank',rel:'noreferrer',text:'Open in Colony Local ↗'}));
go.appendChild(el('button',{'class':'jp-ghost',type:'button','data-jgo':'walk-here',text:'▶ Walk from here'}));
box.appendChild(go);if(!s.link&&s.why)box.appendChild(el('div',{'class':'jp-why',text:'No link: '+s.why}));
var pick=S.shot[s.id]||0,sec=el('div',{});
if(s.shots.length){sec.appendChild(el('img',{'class':'jp-shot',src:s.shots[Math.min(pick,s.shots.length-1)],alt:'The newest screenshot of '+s.name,'data-jgo':'walk-here'}));
if(s.shots.length>1){var th=el('div',{'class':'jp-thumbs'});s.shots.forEach(function(u,i){th.appendChild(el('img',{src:u,alt:'Screenshot '+(i+1),
'class':i===pick?'on':null,'data-jshot':String(i)}))});sec.appendChild(th)}}
else sec.appendChild(el('div',{'class':'jp-noshot',text:'No screenshot kept yet: a walk of this step saves one'}));box.appendChild(sec);
if(s.does||s.shows){var w=el('div',{'class':'jp-sec'},[el('h4',{text:'The step'})]);
if(s.does)w.appendChild(el('p',{},[el('b',{text:'The user'}),document.createTextNode(s.does)]));
if(s.shows)w.appendChild(el('p',{},[el('b',{text:'The screen shows'}),document.createTextNode(s.shows)]));box.appendChild(w)}
var cs=el('div',{'class':'jp-sec'},[el('h4',{text:'Checks · '+s.proofs.length})]);
s.proofs.forEach(function(c){var how={test:'Test',walk:'Persona walk',look:'Your look',none:'No proof yet'}[c.how]||c.how;
var last=c.result?(c.result==='pass'?'passed ':'failed ')+day(c.at):(c.how==='none'?'names no test yet':'not run yet');
cs.appendChild(el('div',{'class':'jp-check'},[el('i',{style:'--c:'+res(c.result)}),el('span',{text:c.says}),el('small',{text:how+' · '+last})]))});
if(s.output)cs.appendChild(el('a',{href:s.output,target:'_blank',rel:'noreferrer',text:'The failing check’s output'}));box.appendChild(cs);
if(s.cards.length){var cc=el('div',{'class':'jp-cards'});s.cards.forEach(function(c){cc.appendChild(el(c.url?'a':'span',{href:c.url||null,target:c.url?'_blank':null,rel:'noreferrer',text:'#'+c.n}))});
box.appendChild(el('div',{'class':'jp-sec'},[el('h4',{text:'Open cards'}),cc]))}
var tm=el('dl',{'class':'jp-times'});[['Last check',s.at?day(s.at)+(s.commit?' · '+s.commit:''):'never'],['Last walk',s.walk||'none'],['Last look',s.look||'none']]
.forEach(function(r){tm.appendChild(el('dt',{text:r[0]}));tm.appendChild(el('dd',{text:r[1]}))});
box.appendChild(el('div',{'class':'jp-sec'},[el('h4',{text:'Timing'}),tm]));box.appendChild(el('div',{'class':'jp-id',text:s.id}))}
function paths(){var out=[];D.trunks.forEach(function(t){out.push({name:human(t.name),steps:t.steps.slice()});
D.branches.filter(function(b){return t.steps.indexOf(b.leaves_at)>=0}).forEach(function(b){var i=t.steps.indexOf(b.leaves_at),
r=b.returns_to?t.steps.indexOf(b.returns_to):-1;out.push({name:human(t.name)+' via '+human(b.name),
steps:t.steps.slice(0,i+1).concat(b.steps,r>=0?t.steps.slice(r):[])})})});
D.branches.filter(function(b){return!D.trunks.some(function(t){return t.steps.indexOf(b.leaves_at)>=0})}).forEach(function(b){out.push({name:human(b.name),steps:b.steps.slice()})});return out}
function walk(id){var all=paths(),pi=0;if(id){var own=L.pos[id]&&L.pos[id].j;
pi=Math.max(0,all.findIndex(function(p){return p.steps.indexOf(id)>=0&&(own===D.trunks[0].name||p.name.indexOf(human(own))>=0)}))}
S.walk={paths:all,p:pi,i:id?Math.max(0,all[pi].steps.indexOf(id)):0};slide()}
function slide(){var w=S.walk,box=document.querySelector('.jw');if(!w){if(box)box.remove();document.body.style.overflow='';return}
if(!box){box=el('div',{'class':'jw',role:'dialog','aria-modal':'true','aria-label':'Walk mode'});document.body.appendChild(box);document.body.style.overflow='hidden'}
while(box.firstChild)box.removeChild(box.firstChild);var path=w.paths[w.p],id=path.steps[w.i],s=D.steps[id];
var sel=el('select',{'aria-label':'Journey','data-jwalk':'path'});w.paths.forEach(function(p,i){var o=el('option',{value:String(i),text:p.name});if(i===w.p)o.selected=true;sel.appendChild(o)});
box.appendChild(el('div',{'class':'jw-top'},[el('b',{text:'Walk'}),sel,el('span',{'class':'jw-count',text:'Step '+(w.i+1)+' of '+path.steps.length}),
el('span',{'class':'spacer'}),el('button',{'class':'jp-ghost',type:'button','data-jwalk':'panel',text:'Details'}),
el('button',{'class':'jp-x',type:'button','data-jwalk':'close','aria-label':'Close Walk mode',text:'×'})]));
var frame=el('div',{'class':'jw-frame'});
frame.appendChild(s.shots.length?el('img',{src:s.shots[0],alt:'The newest screenshot of '+s.name}):el('div',{'class':'jw-none',text:s.shows||'No screenshot kept yet'}));
frame.appendChild(el('div',{'class':'jw-cap c-'+s.colour},[el('i'),el('h3',{text:s.name}),el('span',{text:s.words})]));
if(s.does)frame.appendChild(el('p',{'class':'jw-does',text:s.does}));box.appendChild(el('div',{'class':'jw-main'},[frame]));
var dots=el('div',{'class':'jw-dots'});path.steps.forEach(function(sid,i){dots.appendChild(el('i',{'class':'c-'+D.steps[sid].colour+(i===w.i?' on':''),
'data-jdot':String(i),title:D.steps[sid].name}))});
box.appendChild(el('div',{'class':'jw-foot'},[el('button',{type:'button','data-jwalk':'back',text:'← Back',disabled:w.i===0?'':null}),dots,
el('button',{'class':'next',type:'button','data-jwalk':'next',text:w.i===path.steps.length-1?'Done':'Next →'})]))}
function move(n){var w=S.walk,len=w.paths[w.p].steps.length;if(w.i+n>=len){S.walk=null}else w.i=Math.max(0,w.i+n);slide()}
function start(){var r=root();if(!r||r._j)return;r._j=1;var st=stage(),ptr={},last=null,moved=0,pinch=0;
r.querySelectorAll('[data-jdir]').forEach(function(b){b.setAttribute('aria-pressed',String(b.getAttribute('data-jdir')===S.dir))});
L=layout();fit();panel();
st.addEventListener('pointerdown',function(ev){if(ev.target.closest('.jv-panel,.jv-mini'))return;st.setPointerCapture(ev.pointerId);ptr[ev.pointerId]={x:ev.clientX,y:ev.clientY};moved=0;
if(Object.keys(ptr).length===2){var a=Object.values(ptr);pinch=Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y)}else st.classList.add('drag')});
st.addEventListener('pointermove',function(ev){if(!ptr[ev.pointerId])return;var p=ptr[ev.pointerId],dx=ev.clientX-p.x,dy=ev.clientY-p.y;
ptr[ev.pointerId]={x:ev.clientX,y:ev.clientY};var a=Object.values(ptr);
if(a.length===2){var d=Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y),rc=st.getBoundingClientRect();if(pinch)zoomAt(d/pinch,(a[0].x+a[1].x)/2-rc.left,(a[0].y+a[1].y)/2-rc.top);pinch=d;moved=9;return}
moved+=Math.abs(dx)+Math.abs(dy);if(moved>4){S.t.x+=dx;S.t.y+=dy;draw()}});
function up(ev){delete ptr[ev.pointerId];if(Object.keys(ptr).length<2)pinch=0;if(!Object.keys(ptr).length)st.classList.remove('drag')}
st.addEventListener('pointerup',up);st.addEventListener('pointercancel',up);
st.addEventListener('wheel',function(ev){if(ev.target.closest('.jv-panel'))return;ev.preventDefault();var rc=st.getBoundingClientRect();
if(ev.ctrlKey||ev.metaKey||Math.abs(ev.deltaY)>40&&!ev.deltaX)zoomAt(Math.exp(-ev.deltaY*(ev.ctrlKey?.012:.0022)),ev.clientX-rc.left,ev.clientY-rc.top);
else{S.t.x-=ev.deltaX;S.t.y-=ev.deltaY;draw()}},{passive:false});
st.addEventListener('click',function(ev){if(moved>4)return;var t=ev.target.closest('[data-tog]');
if(t){S.closed[t.getAttribute('data-tog')]=!S.closed[t.getAttribute('data-tog')];L=layout();fit();return}
var n=ev.target.closest('[data-step]');if(n){select(n.getAttribute('data-step'));return}
var mc=ev.target.closest('.jv-mini');if(mc&&mc._map){var rc=mc.getBoundingClientRect(),m=mc._map,z=size();
var wx=(ev.clientX-rc.left-m.ox)/m.k,wy=(ev.clientY-rc.top-m.oy)/m.k;S.t.x=z.w/2-wx*KX();S.t.y=z.h/2-wy*S.t.k;draw();return}
if(!ev.target.closest('.jv-panel')&&S.sel){select(null)}});
st.addEventListener('keydown',function(ev){var n=ev.target.closest&&ev.target.closest('[data-step],[data-tog]');
if(n&&(ev.key==='Enter'||ev.key===' ')){ev.preventDefault();n.dispatchEvent(new MouseEvent('click',{bubbles:true}));return}
if(ev.target!==st)return;var m={ArrowLeft:[40,0],ArrowRight:[-40,0],ArrowUp:[0,40],ArrowDown:[0,-40]}[ev.key];
if(m){ev.preventDefault();S.t.x+=m[0];S.t.y+=m[1];draw()}else if(ev.key==='+'||ev.key==='=')zoomBy(1.25);else if(ev.key==='-')zoomBy(.8);else if(ev.key==='0')fit()});
window.addEventListener('resize',function(){if(root())fit()})}
document.addEventListener('click',function(ev){var r=root();if(!r)return;var b=ev.target.closest('[data-jdir],[data-jgo],[data-jshot],[data-jwalk],[data-jdot]');if(!b)return;
if(b.hasAttribute('data-jdir')){S.dir=b.getAttribute('data-jdir');try{localStorage.setItem('colony-jdir',S.dir)}catch(e){}
r.querySelectorAll('[data-jdir]').forEach(function(x){x.setAttribute('aria-pressed',String(x===b))});L=layout();fit();return}
var go=b.getAttribute('data-jgo');if(go==='in')zoomBy(1.3);else if(go==='out')zoomBy(1/1.3);else if(go==='fit')fit();
else if(go==='close')select(null);else if(go==='walk')walk(S.sel);else if(go==='walk-here')walk(S.sel);
if(b.hasAttribute('data-jshot')){S.shot[S.sel]=+b.getAttribute('data-jshot');panel()}
var wk=b.getAttribute('data-jwalk');if(wk==='close'){S.walk=null;slide()}else if(wk==='next')move(1);else if(wk==='back')move(-1);
else if(wk==='panel'){var id=S.walk.paths[S.walk.p].steps[S.walk.i];S.walk=null;slide();select(id)}
if(b.hasAttribute('data-jdot')){S.walk.i=+b.getAttribute('data-jdot');slide()}});
document.addEventListener('change',function(ev){if(ev.target.getAttribute&&ev.target.getAttribute('data-jwalk')==='path'){S.walk.p=+ev.target.value;S.walk.i=0;slide()}});
document.addEventListener('keydown',function(ev){if(!S.walk){if(ev.key==='Escape'&&S.sel)select(null);return}
if(ev.key==='ArrowRight'){ev.preventDefault();move(1)}else if(ev.key==='ArrowLeft'){ev.preventDefault();move(-1)}else if(ev.key==='Escape'){S.walk=null;slide()}});
window.colonyJourneys={update:function(text){D=parse(text);if(S.sel&&!D.steps[S.sel])S.sel=null;L=layout();if(S.t)draw();panel();if(S.walk)slide()}};
var first=document.getElementById('j-data');if(first){D=parse(first.textContent);start()}
})();
"""
