"""The dashboard's Journeys view: a playable map of the project's user journeys, drawn in plain SVG by the page's own
script from the steps as JSON (data), with no library.

The map is a transit line: each step a station, the trunk down the middle and each branch a line beside the step it
leaves at, joining the trunk again at the step it returns to. The canvas fills the view: drag pans it, the wheel, a
pinch and the − and + buttons zoom it, and Fit shows the whole tree with every label whole. Each branch opens and closes
at the step it leaves at. A click, a tap or Enter on a step opens its side panel (a bottom sheet on a phone): what the
user does and what the screen shows, its state with the level of proof behind it, and whether its inputs are declared
only; three sections, Verification (its tests, each passed, failed or blocked with its last run and its level of
proof), Validation (its persona walks and the person's looks) and Cards (its open cards), each saying so when empty
(sections); its last check, walk and look, its kept screenshots, and Open in Colony Local, signed in at that step. Walk
mode steps through one journey screen by screen, with Next, Back and the arrow keys. Step ids stay out of the map and
show only in a panel. The view keeps its pan, zoom, open branches, panel and walk when the page's refresh swaps the
body in. Python 3.11+ standard library only.
"""
from __future__ import annotations

import html
import json
import urllib.parse
from typing import TYPE_CHECKING

from colony.journeys import SHOWN

if TYPE_CHECKING:
    from colony.dashboard import Spot, Trail


def shot_url(step_id: str, name: str) -> str:
    return "/journeys/shot?" + urllib.parse.urlencode({"step": step_id, "name": name})


def sections(spot: Spot, cards: list[dict]) -> list[dict]:
    """The panel's three sections, in order, each with its heading, its rows and the line it shows with none:
    Verification, the step's tests; Validation, its persona walks and the person's looks; and Cards, the open cards
    naming it. A row is what it says, how it is proven, and its newest result and time, or a card's link."""
    tests = [p for p in spot.proofs if p["how"] not in ("walk", "look")]
    walks = [p for p in spot.proofs if p["how"] in ("walk", "look")]
    for how, last in (("walk", spot.walk), ("look", spot.look)):
        if last and not any(p["how"] == how for p in walks):
            walks.append({"says": "Last persona walk" if how == "walk" else "Your last look", "how": how,
                          "result": last.split(" ", 1)[0], "at": None, "note": last})
    return [{"title": "Verification", "rows": tests, "empty": "No test checks this step yet."},
            {"title": "Validation", "rows": walks, "empty": "No persona walk or look of this step yet."},
            {"title": "Cards", "rows": [{"says": f"#{c['n']}", "url": c["url"]} for c in cards],
             "empty": "No open card names this step."}]


def step_data(spot: Spot, colour_words: dict[str, str], repo: str) -> dict:
    """One step as the script reads it: everything its node, panel and slide show."""
    cards = [{"n": n, "url": f"https://github.com/{repo}/issues/{n}" if repo else ""} for n in spot.cards]
    return {"id": spot.id, "name": spot.name or spot.id, "colour": spot.colour,
            "words": colour_words.get(spot.colour, spot.colour), "checks": spot.checks, "commit": spot.commit,
            "at": spot.at, "walk": spot.walk, "look": spot.look, "link": spot.link, "why": spot.why,
            "output": spot.output, "does": spot.does, "shows": spot.shows, "proofs": spot.proofs,
            "proof": spot.proof, "declared": spot.declared,
            "cards": cards, "sections": sections(spot, cards), "shots": [shot_url(spot.id, name) for name in spot.shots]}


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
    """The Journeys view: its bar with the count of steps by state, Walk and the zoom controls; the canvas and the
    panel the script fills; and what each state's colour means."""
    e = html.escape
    if note:
        return f'<section class="box" id="journeys"><h2>Journeys</h2><div class="empty">{e(note)}.</div></section>'
    found = data(trees, colour_words, repo)
    counted = {c: sum(s["colour"] == c for s in found["steps"].values()) for c in colour_words}
    count = " · ".join(f"{n} {SHOWN.get(state, state)}" for state, n in counted.items() if n)
    legend = "".join(f'<span><i class="c-{c}"></i>{e(words)}</span>' for c, words in colour_words.items())
    return (f'<section class="box jv" id="journeys"><div class="jv-bar"><h2>Journeys <span class="n">· '
            f'{len(found["steps"])} steps · {e(count)}</span></h2><span class="spacer"></span>'
            '<button class="mini jv-walk" type="button" data-jgo="walk">&#9654; Walk</button>'
            '<div class="jv-zoom" role="group" aria-label="Zoom"><button class="mini" type="button" data-jgo="out" '
            'title="Zoom out" aria-label="Zoom out">&#8722;</button><button class="mini" type="button" data-jgo="in" '
            'title="Zoom in" aria-label="Zoom in">+</button><button class="mini" type="button" data-jgo="fit" '
            'title="Fit the whole tree">Fit</button></div></div>'
            '<div class="jv-stage" tabindex="0" aria-label="Journey map: drag to move, scroll or pinch to zoom">'
            '<svg class="jv-svg" role="img" aria-label="The journey map"></svg>'
            '<aside class="jv-panel glass" aria-live="polite"></aside></div>'
            f'<div class="legend j-legend">{legend}<span>A click on a step opens it</span></div>'
            f'<script type="application/json" id="j-data">{script_json(found)}</script></section>')


STYLE = """
.c-verified{--c:var(--success)}.c-failing{--c:var(--danger)}.c-blocked{--c:var(--info)}
.c-intermittent{--c:var(--warning)}.c-stale{--c:var(--grey)}.c-unobserved{--c:var(--line)}
.c-planned{--c:var(--ink-faint)}.j-legend i{background:var(--c)}
.jv{padding:12px 12px 10px;display:flex;flex-direction:column;gap:8px}
.jv-bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.jv-bar h2{margin:0}.jv-bar .spacer{flex:1}
.jv-zoom{display:inline-flex;gap:2px;padding:2px;border-radius:var(--radius-full);
background:var(--surface-content);box-shadow:inset 0 0 0 1px var(--glass-edge)}
.jv-zoom .mini{box-shadow:none;min-width:30px}.jv-walk{font-weight:600}
.jv-stage{position:relative;height:clamp(460px,calc(100svh - 190px),1100px);border-radius:var(--radius-md);
overflow:hidden;touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none;
background:radial-gradient(circle at 1px 1px,var(--line-subtle) 1px,transparent 1.5px) 0 0/var(--dot,24px) var(--dot,24px),
color-mix(in oklch,var(--surface) 40%,transparent);box-shadow:inset 0 0 0 1px var(--glass-edge)}
.jv-stage.drag{cursor:grabbing}.jv-stage:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
.jv-svg{position:absolute;inset:0;width:100%;height:100%;display:block}
.jv-svg text{font:12.5px var(--font-body);fill:var(--ink)}.jv-svg .sub{font-size:11px;fill:var(--ink-muted)}
.jv-svg .lane-name{font-size:10.5px;font-weight:700;letter-spacing:.08em;fill:var(--ink-faint);text-transform:uppercase}
.jv-svg .node{cursor:pointer}.jv-svg .node:focus{outline:none}.jv-svg .hit{fill:transparent}
.jv-svg .halo{fill:none;stroke:var(--ink);stroke-width:2;opacity:0}.jv-svg .node.on .halo{opacity:1}
.jv-svg .node:hover .halo,.jv-svg .node:focus-visible .halo{opacity:.45}
.jv-svg .tog{cursor:pointer}.jv-svg .tog circle{fill:var(--surface-raised);stroke:var(--line);stroke-width:1.5}
.jv-svg .tog text{font-size:13px;font-weight:700;fill:var(--ink-muted);text-anchor:middle;dominant-baseline:central}
.jv-svg .stub rect{fill:var(--surface-content);stroke:var(--line);stroke-dasharray:4 3}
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
.jp-empty{font-size:12.5px;color:var(--ink-faint);padding:6px 0;border-top:1px solid var(--line-subtle)}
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
.jv-panel{top:auto;left:0;right:0;bottom:0;width:auto;max-height:62%;border-radius:18px 18px 0 0;
transform:translateY(calc(100% + 24px))}.jv-panel.open{transform:none}
.jw-dots{display:none}.jw-frame img,.jw-none{max-height:calc(100svh - 270px)}}
"""

SCRIPT = r"""
(function(){
var NS='http://www.w3.org/2000/svg';
var S={closed:{},sel:null,t:null,walk:null,shot:{}};
var D=null,L=null,G=58,C=300,PANEL=390;  // world units: a row, a column; the panel's width beside the map
function el(tag,attrs,kids){var n=document.createElement(tag);for(var k in attrs||{}){if(k==='text')n.textContent=attrs[k];
else if(attrs[k]!=null&&attrs[k]!==false)n.setAttribute(k,attrs[k])}(kids||[]).forEach(function(c){if(c)n.appendChild(c)});return n}
function sv(tag,attrs,kids){var n=document.createElementNS(NS,tag);for(var k in attrs||{}){if(k==='text')n.textContent=attrs[k];
else if(attrs[k]!=null)n.setAttribute(k,attrs[k])}(kids||[]).forEach(function(c){if(c)n.appendChild(c)});return n}
function human(name){var s=String(name||'').replace(/[-_]+/g,' ');return s.charAt(0).toUpperCase()+s.slice(1)}
function day(at){if(!at)return'';var d=new Date(at*1000);return d.toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}
function col(c){return{verified:'var(--success)',failing:'var(--danger)',blocked:'var(--info)',intermittent:'var(--warning)',stale:'var(--grey)',unobserved:'var(--line)',planned:'var(--ink-faint)'}[c]||'var(--grey)'}
function res(r){return r==='pass'?'var(--success)':r==='fail'?'var(--danger)':r==='blocked'?'var(--info)':'var(--grey)'}
function root(){return document.getElementById('journeys')}
function parse(text){var d=JSON.parse(text);d.trunks=d.journeys.filter(function(j){return!j.leaves_at&&!j.returns_to});
d.branches=d.journeys.filter(function(j){return j.leaves_at||j.returns_to});return d}
// Where each step stands in world units, each lane's line, the branch toggles and closed-branch stubs, and the edges
// where a branch leaves its trunk step and returns.
function layout(){var pos={},lanes=[],togs=[],stubs=[],x0=0,min={};
function trunk(j){var y=0,side=0;j.steps.forEach(function(id){y=Math.max(y,min[id]||0);pos[id]={x:x0,y:y,j:j.name,trunk:true};
D.branches.filter(function(b){return b.leaves_at===id}).forEach(function(b){var sx=x0+(side%2?-C:C);side++;
togs.push({b:b.name,x:x0+(sx-x0)*.5,y:y+G*.5,open:!S.closed[b.name]});
if(S.closed[b.name]){stubs.push({b:b,x:sx,y:y+G});if(b.returns_to)min[b.returns_to]=Math.max(min[b.returns_to]||0,y+G*2);return}
var by=y+G;b.steps.forEach(function(sid){pos[sid]={x:sx,y:by,j:b.name,right:sx>x0};by+=G});
lanes.push({b:b,x:sx,tx:x0,y0:y+G,y1:by-G,ids:b.steps});if(b.returns_to)min[b.returns_to]=Math.max(min[b.returns_to]||0,by)});
y+=G});lanes.push({b:j,x:x0,y0:0,y1:y-G,trunk:true,ids:j.steps});x0+=C*3}
D.trunks.forEach(trunk);
D.branches.filter(function(b){return!pos[b.leaves_at]&&!b.steps.some(function(s){return pos[s]})}).forEach(function(b){
var y=0;b.steps.forEach(function(sid){pos[sid]={x:x0,y:y,j:b.name,right:true};y+=G});lanes.push({b:b,x:x0,tx:x0-C,y0:0,y1:y-G,ids:b.steps});x0+=C*2});
var edges=[];D.branches.forEach(function(b){var f=b.steps[0],l=b.steps[b.steps.length-1];
if(pos[b.leaves_at]&&pos[f])edges.push({a:b.leaves_at,b:f});if(b.returns_to&&pos[l]&&pos[b.returns_to])edges.push({a:l,b:b.returns_to})});
var ys=[];Object.keys(pos).forEach(function(k){ys.push(pos[k].y)});stubs.forEach(function(s){ys.push(s.y)});
return{pos:pos,edges:edges,lanes:lanes,togs:togs,stubs:stubs,box:{y0:Math.min.apply(0,ys),y1:Math.max.apply(0,ys)}}}
function stage(){return root().querySelector('.jv-stage')}
function size(){var r=stage().getBoundingClientRect();return{w:r.width,h:r.height}}
function phone(){return size().w<=700}
// A phone puts every label on the right of its line, so a branch beside the trunk needs no room for the trunk's.
function right(id){var p=L.pos[id];return p.trunk?phone():p.right}
function sub(s){return s.words+(s.checks?' · '+s.checks+' check'+(s.checks>1?'s':''):'')}
var ctx=null;
function tw(text,kind){if(!ctx)ctx=document.createElement('canvas').getContext('2d');
var fam=getComputedStyle(root().querySelector('.jv-svg text')||root()).fontFamily;
ctx.font=(kind==='sub'?'500 11px ':kind==='lane'?'700 10.5px ':'700 12.5px ')+fam;
return kind==='lane'?ctx.measureText(String(text).toUpperCase()).width+String(text).length*.84:ctx.measureText(text).width}
function lw(id,k){var s=D.steps[id],w=tw(s.name);return k>.9?Math.max(w,tw(sub(s),'sub')):w}
function laneText(l){return human(l.b.name)+(l.trunk?'':' · '+l.b.steps.length+' steps')}
function stubText(s){return human(s.b.name)+' · '+s.b.steps.length+' steps'}
// The map's left and right edge on screen at column scale kx, labels included, with x=0 at world x=0.
function extent(kx,k){var x0=Infinity,x1=-Infinity;function add(a,b){x0=Math.min(x0,a);x1=Math.max(x1,b)}
Object.keys(L.pos).forEach(function(id){var x=L.pos[id].x*kx,w=lw(id,k);add(x-14,x+14);if(right(id))add(x,x+18+w);else add(x-18-w,x)});
L.lanes.forEach(function(l){if(l.trunk){var w=tw(laneText(l),'lane');add(l.x*kx-w/2,l.x*kx+w/2)}});
L.stubs.forEach(function(s){var w=tw(stubText(s),'sub')+28;add(s.x*kx-w/2,s.x*kx+w/2)});return{x0:x0,x1:x1}}
// Fit: the rows fill the height, and the columns sit as far apart as the width allows, down to the least gap a
// branch's line needs, so every label shows whole.
function fit(){var z=size(),b=L.box,pad=phone()?36:56,edge=phone()?12:28,open=S.sel&&!phone()?PANEL:0;
var k=Math.max(.18,Math.min(1.15,(z.h-2*pad)/Math.max(1,b.y1-b.y0))),avail=z.w-open-2*edge;
var gap=phone()?48:150,least=phone()?40:60,e=extent(gap/C,k);
for(var i=0;i<3&&e.x1-e.x0>avail&&gap>least;i++){gap=Math.max(least,gap-(e.x1-e.x0-avail));e=extent(gap/C,k)}
S.t={k:k,kx:gap/C,x:edge+(avail-(e.x1-e.x0))/2-e.x0,y:z.h/2-(b.y0+b.y1)/2*k};draw()}
function Q(x,y){return{x:S.t.x+x*S.t.kx,y:S.t.y+y*S.t.k}}
function P(id){var p=L.pos[id];return Q(p.x,p.y)}
function line(trunk,d){return{d:d,fill:'none','stroke-linecap':'round','stroke-linejoin':'round',
stroke:trunk?'var(--ink-muted)':'var(--info)','stroke-width':5}}
function nodeFor(id,g){var s=D.steps[id],p=P(id),k=S.t.k,big=k>.9,on=S.sel===id,r=right(id),w=lw(id,k);
var n=sv('g',{'class':'node'+(on?' on':''),'data-step':id,tabindex:'0',role:'button','aria-label':s.name+', '+s.words,
transform:'translate('+p.x+','+p.y+')'});
n.appendChild(sv('rect',{'class':'hit',x:r?-14:-(w+24),y:-14,width:w+38,height:big?32:28,rx:14}));
n.appendChild(sv('circle',{'class':'halo',r:14}));
n.appendChild(sv('circle',{r:9,fill:'var(--surface-raised)',stroke:col(s.colour),'stroke-width':4}));
n.appendChild(sv('circle',{r:3.4,fill:col(s.colour)}));
var lx=r?18:-18,anc=r?'start':'end';
n.appendChild(sv('text',{x:lx,y:big?-1:4,'text-anchor':anc,'font-weight':on?700:500,text:s.name}));
if(big)n.appendChild(sv('text',{'class':'sub',x:lx,y:13,'text-anchor':anc,text:sub(s)}));
g.appendChild(n)}
function draw(){var svg=root().querySelector('.jv-svg');while(svg.firstChild)svg.removeChild(svg.firstChild);
var k=S.t.k;stage().style.backgroundPosition=S.t.x+'px '+S.t.y+'px';
stage().style.setProperty('--dot',24*Math.max(.6,Math.min(1.6,k))+'px');var g=sv('g');svg.appendChild(g);
L.lanes.forEach(function(l){var a=Q(l.x,l.y0),b=Q(l.x,l.y1);
if(l.trunk)g.appendChild(sv('text',{'class':'lane-name',x:a.x,y:a.y-24,'text-anchor':'middle',text:laneText(l)}));
else{var lx=a.x+(l.x>l.tx?-16:16),my=(a.y+b.y)/2;  // a branch's name runs along its line, on the trunk's side
g.appendChild(sv('text',{'class':'lane-name',x:0,y:0,'text-anchor':'middle',transform:'translate('+lx+','+my+') rotate(-90)',text:laneText(l)}))}
var ids=l.ids.filter(function(id){return L.pos[id]});if(ids.length>1)g.appendChild(sv('path',line(l.trunk,
'M'+ids.map(function(id){var p=P(id);return p.x+','+p.y}).join('L'))))});
L.edges.forEach(function(e){var a=P(e.a),b=P(e.b),my=(a.y+b.y)/2;
g.appendChild(sv('path',line(false,'M'+a.x+','+a.y+'C'+a.x+','+my+' '+b.x+','+my+' '+b.x+','+b.y)))});
L.stubs.forEach(function(s){var p=Q(s.x,s.y),t=stubText(s),w=tw(t,'sub')+28;
var n=sv('g',{'class':'stub tog','data-tog':s.b.name,transform:'translate('+p.x+','+p.y+')',role:'button',tabindex:'0','aria-label':'Open '+t});
n.appendChild(sv('rect',{x:-w/2,y:-14,width:w,height:28,rx:14}));
n.appendChild(sv('text',{'text-anchor':'middle',y:4.5,'class':'sub',text:t}));g.appendChild(n);
var a=P(s.b.leaves_at);
g.insertBefore(sv('path',{d:'M'+a.x+','+a.y+'C'+a.x+','+(a.y+p.y)/2+' '+p.x+','+(a.y+p.y)/2+' '+p.x+','+(p.y-14),fill:'none',
stroke:'var(--line)','stroke-width':2,'stroke-dasharray':'4 4'}),g.firstChild)});
Object.keys(L.pos).forEach(function(id){nodeFor(id,g)});
L.togs.forEach(function(t){var p=Q(t.x,t.y);var n=sv('g',{'class':'tog','data-tog':t.b,transform:'translate('+p.x+','+p.y+')',
role:'button',tabindex:'0','aria-label':(t.open?'Close ':'Open ')+human(t.b)});n.appendChild(sv('title',{text:(t.open?'Close ':'Open ')+human(t.b)}));
n.appendChild(sv('circle',{r:11}));n.appendChild(sv('text',{text:t.open?'−':'+'}));g.appendChild(n)})}
function zoomAt(f,cx,cy){var t=S.t,wx=(cx-t.x)/t.kx,wy=(cy-t.y)/t.k,k=Math.max(.15,Math.min(3,t.k*f));f=k/t.k;
t.k=k;t.kx*=f;t.x=cx-wx*t.kx;t.y=cy-wy*t.k;draw()}
function zoomBy(f){var z=size();zoomAt(f,z.w/2,z.h/2)}
function select(id){var a=document.activeElement,keys=!!(a&&a.closest&&a.closest('.jv-svg [data-step]'));
S.sel=id;draw();panel();if(id)centre(id);
if(id&&keys){var n=root().querySelector('.jv-svg [data-step="'+CSS.escape(id)+'"]');if(n)n.focus({preventScroll:true})}}
function centre(id){var z=size(),p=P(id),mob=phone(),open=mob?0:PANEL;
var tx=(z.w-open)/2,ty=mob?z.h*.22:z.h/2;if(p.x<40||p.x>z.w-open-40||p.y<40||p.y>(mob?z.h*.38:z.h-40)){S.t.x+=tx-p.x;S.t.y+=ty-p.y;draw();return}
// The desktop panel covers the map's right side: slide the map left until its labels clear the panel, as far as its left edge allows.
if(!mob){var e=extent(S.t.kx,S.t.k),over=S.t.x+e.x1-(z.w-open-12),room=S.t.x+e.x0-12;if(over>0&&room>0){S.t.x-=Math.min(over,room);draw()}}}
function panel(){var box=root().querySelector('.jv-panel');while(box.firstChild)box.removeChild(box.firstChild);
var s=S.sel&&D.steps[S.sel];box.classList.toggle('open',!!s);if(!s)return;
box.appendChild(el('div',{'class':'jp-head'},[el('div',{},[el('h3',{text:s.name}),
el('span',{'class':'jp-pill c-'+s.colour},[el('i'),document.createTextNode(s.words+(s.proof?' by '+s.proof:'')+' · '+human(L.pos[s.id].j))])]),
el('button',{'class':'jp-x',type:'button','data-jgo':'close','aria-label':'Close',text:'×'})]));
var go=el('div',{'class':'jp-go'});
if(s.link)go.appendChild(el('a',{'class':'jp-open',href:s.link,target:'_blank',rel:'noreferrer',text:'Open in Colony Local ↗'}));
go.appendChild(el('button',{'class':'jp-ghost',type:'button','data-jgo':'walk-here',text:'▶ Walk from here'}));
box.appendChild(go);if(!s.link&&s.why)box.appendChild(el('div',{'class':'jp-why',text:'No link: '+s.why}));
if(s.declared)box.appendChild(el('div',{'class':'jp-why',text:'Declared inputs only: no run recorded the files this step runs'}));
var pick=S.shot[s.id]||0,sec=el('div',{});
if(s.shots.length){sec.appendChild(el('img',{'class':'jp-shot',src:s.shots[Math.min(pick,s.shots.length-1)],alt:'The newest screenshot of '+s.name,'data-jgo':'walk-here'}));
if(s.shots.length>1){var th=el('div',{'class':'jp-thumbs'});s.shots.forEach(function(u,i){th.appendChild(el('img',{src:u,alt:'Screenshot '+(i+1),
'class':i===pick?'on':null,'data-jshot':String(i)}))});sec.appendChild(th)}}
else sec.appendChild(el('div',{'class':'jp-noshot',text:'No screenshot kept yet: a walk of this step saves one'}));box.appendChild(sec);
if(s.does||s.shows){var w=el('div',{'class':'jp-sec'},[el('h4',{text:'The step'})]);
if(s.does)w.appendChild(el('p',{},[el('b',{text:'The user'}),document.createTextNode(s.does)]));
if(s.shows)w.appendChild(el('p',{},[el('b',{text:'The screen shows'}),document.createTextNode(s.shows)]));box.appendChild(w)}
// Verification, Validation and Cards, each under its own heading, with its empty line when it has no row.
s.sections.forEach(function(sc){var cs=el('div',{'class':'jp-sec','data-jsec':sc.title},[el('h4',{text:sc.title+' · '+sc.rows.length})]);
if(!sc.rows.length)cs.appendChild(el('div',{'class':'jp-empty',text:sc.empty}));
else if(sc.title==='Cards'){var cc=el('div',{'class':'jp-cards'});sc.rows.forEach(function(c){cc.appendChild(el(c.url?'a':'span',{href:c.url||null,target:c.url?'_blank':null,rel:'noreferrer',text:c.says}))});cs.appendChild(cc)}
else sc.rows.forEach(function(c){var how=c.proof?human(c.proof):{test:'Test',walk:'Persona walk',look:'Your look',none:'No proof yet'}[c.how]||c.how;
var last=c.note||(c.result?(c.result==='pass'?'passed ':'failed ')+day(c.at):(c.how==='none'?'names no test yet':'not run yet'));
cs.appendChild(el('div',{'class':'jp-check'},[el('i',{style:'--c:'+res(c.result)}),el('span',{text:c.says}),el('small',{text:how+' · '+last})]))});
if(sc.title==='Verification'&&s.output)cs.appendChild(el('a',{href:s.output,target:'_blank',rel:'noreferrer',text:'The failing check’s output'}));box.appendChild(cs)});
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
function start(){var r=root();if(!r||r._j)return;r._j=1;var st=stage(),ptr={},moved=0,pinch=0;
L=layout();fit();panel();
// The stage captures a pointer only once it drags or pinches: a capture on press would send the click to the stage,
// and a click on a step would open nothing.
function grab(id){try{if(!st.hasPointerCapture(id))st.setPointerCapture(id)}catch(e){}}
st.addEventListener('pointerdown',function(ev){if(ev.target.closest('.jv-panel'))return;ptr[ev.pointerId]={x:ev.clientX,y:ev.clientY};moved=0;
var ids=Object.keys(ptr);if(ids.length===2){ids.forEach(function(i){grab(+i)});var a=Object.values(ptr);pinch=Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y)}});
st.addEventListener('pointermove',function(ev){if(!ptr[ev.pointerId])return;var p=ptr[ev.pointerId],dx=ev.clientX-p.x,dy=ev.clientY-p.y;
ptr[ev.pointerId]={x:ev.clientX,y:ev.clientY};var a=Object.values(ptr);
if(a.length===2){var d=Math.hypot(a[0].x-a[1].x,a[0].y-a[1].y),rc=st.getBoundingClientRect();if(pinch)zoomAt(d/pinch,(a[0].x+a[1].x)/2-rc.left,(a[0].y+a[1].y)/2-rc.top);pinch=d;moved=9;return}
moved+=Math.abs(dx)+Math.abs(dy);if(moved>4){grab(ev.pointerId);st.classList.add('drag');S.t.x+=dx;S.t.y+=dy;draw()}});
function up(ev){delete ptr[ev.pointerId];if(Object.keys(ptr).length<2)pinch=0;if(!Object.keys(ptr).length)st.classList.remove('drag')}
st.addEventListener('pointerup',up);st.addEventListener('pointercancel',up);
st.addEventListener('wheel',function(ev){if(ev.target.closest('.jv-panel'))return;ev.preventDefault();var rc=st.getBoundingClientRect();
if(ev.ctrlKey||ev.metaKey||Math.abs(ev.deltaY)>40&&!ev.deltaX)zoomAt(Math.exp(-ev.deltaY*(ev.ctrlKey?.012:.0022)),ev.clientX-rc.left,ev.clientY-rc.top);
else{S.t.x-=ev.deltaX;S.t.y-=ev.deltaY;draw()}},{passive:false});
st.addEventListener('click',function(ev){if(moved>4)return;var t=ev.target.closest('[data-tog]');
if(t){S.closed[t.getAttribute('data-tog')]=!S.closed[t.getAttribute('data-tog')];L=layout();fit();return}
var n=ev.target.closest('[data-step]');if(n){select(n.getAttribute('data-step'));return}
if(!ev.target.closest('.jv-panel')&&S.sel){select(null)}});
st.addEventListener('keydown',function(ev){var n=ev.target.closest&&ev.target.closest('[data-step],[data-tog]');
if(n&&(ev.key==='Enter'||ev.key===' ')){ev.preventDefault();moved=0;n.dispatchEvent(new MouseEvent('click',{bubbles:true}));return}
if(ev.target!==st)return;var m={ArrowLeft:[40,0],ArrowRight:[-40,0],ArrowUp:[0,40],ArrowDown:[0,-40]}[ev.key];
if(m){ev.preventDefault();S.t.x+=m[0];S.t.y+=m[1];draw()}else if(ev.key==='+'||ev.key==='=')zoomBy(1.25);else if(ev.key==='-')zoomBy(.8);else if(ev.key==='0')fit()});
window.addEventListener('resize',function(){if(root())fit()})}
document.addEventListener('click',function(ev){var r=root();if(!r)return;var b=ev.target.closest('[data-jgo],[data-jshot],[data-jwalk],[data-jdot]');if(!b)return;
var go=b.getAttribute('data-jgo');if(go==='in')zoomBy(1.3);else if(go==='out')zoomBy(1/1.3);else if(go==='fit')fit();
else if(go==='close')select(null);else if(go==='walk'||go==='walk-here')walk(S.sel);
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
