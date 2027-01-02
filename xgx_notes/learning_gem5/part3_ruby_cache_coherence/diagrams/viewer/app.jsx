import React,{useEffect,useMemo,useState} from 'react';
import { createRoot } from 'react-dom/client';
import { ReactFlow, ReactFlowProvider, Background, Controls, MiniMap, Handle, Position, MarkerType, useNodesState, useReactFlow } from '@xyflow/react';
import ELK from 'elkjs/lib/elk.bundled.js';
import '@xyflow/react/dist/style.css';
import './style.css';

const graph=JSON.parse(document.getElementById('graph').textContent);
const elk=new ELK();
const access={public:'+',private:'−',protected:'#'};
const location=r=>r?.file ? r.file+(r.line ? ':'+r.line : '') : 'Location unavailable';
const signature=(r,isMethod)=> {
  const prefix=(access[r.access]||'')+' '+(r.is_static?'static ':'')+(r.is_virtual?'virtual ':'');
  return prefix+r.name+(isMethod?'('+(r.parameters||[]).map(p=>[p.type,p.name].filter(Boolean).join(' ')).join(', ')+')':'')+(r.type?' : '+r.type:'')+(r.is_const?' const':'');
};
function shortlist(records,indices,limit){
  if(Array.isArray(indices)) return indices.slice(0,limit).map(i=>records[i]);
  return records.map((v,i)=>({v,i})).sort((a,b)=>(b.v.access==='public')-(a.v.access==='public')||a.i-b.i).slice(0,limit).map(x=>x.v);
}
function ClassNode({data,selected}){
  const c=data.record, groups=[];
  if(data.mode!=='compact'&&data.showMembers) groups.push(['Members',data.mode==='all'?c.members:shortlist(c.members,c.annotation.core_members,4),false]);
  if(data.mode!=='compact'&&data.showMethods) groups.push(['Methods',data.mode==='all'?c.methods:shortlist(c.methods,c.annotation.core_methods,4),true]);
  return <div className={'class-node '+(selected?'chosen':'')} style={{opacity:data.dim ? .35 : 1}}>
    <Handle type="target" position={Position.Top}/><div className="class-title"><span>{c.type}</span><strong title={c.display_name}>{c.display_name}</strong></div>
    {groups.map(([label,rows,method])=><div key={label} className="group"><small>{label} · {method?c.methods.length:c.members.length}</small>{rows.map((r,i)=><code key={i} title={signature(r,method)}>{signature(r,method)}</code>)}</div>)}
    <Handle type="source" position={Position.Bottom}/>
  </div>;
}
const nodeTypes={uml:ClassNode};
function Explorer(){
  const [query,setQuery]=useState(''),[mode,setMode]=useState('core'),[showMembers,setMembers]=useState(true),[showMethods,setMethods]=useState(true),[rel,setRel]=useState('all'),[focus,setFocus]=useState(false),[selected,setSelected]=useState(graph.nodes[0]?.id),[layoutError,setLayoutError]=useState('');
  const [nodes,setNodes,onNodesChange]=useNodesState([]);
  const flow=useReactFlow();
  const byId=useMemo(()=>new Map(graph.nodes.map(n=>[n.id,n])),[]);
  const neighbors=useMemo(()=>new Set(graph.edges.filter(e=>e.source===selected||e.target===selected).flatMap(e=>[e.source,e.target])),[selected]);
  const filtered=useMemo(()=>graph.edges.filter(e=>rel==='all'||e.type===rel),[rel]);
  const edges=useMemo(()=>filtered.map(e=>({...e, type:'smoothstep', label:[e.type,e.label].filter(Boolean).join(' · '), markerEnd:{type:MarkerType.ArrowClosed}, animated:false, style:{opacity:(focus&&(!neighbors.has(e.source)||!neighbors.has(e.target))) ? .2 : 1,stroke:e.source===selected||e.target===selected?'#2563eb':'#8190a4'},labelStyle:{fontSize:10}})),[filtered,focus,neighbors,selected]);
  useEffect(()=>{
    let cancelled=false;
    const initial=graph.nodes.map((record,i)=>({id:record.id,type:'uml',position:{x:(i%3)*350,y:Math.floor(i/3)*290},data:{record,mode,showMembers,showMethods,dim:false}}));
    setNodes(initial);
    const model={id:'root',layoutOptions:{'elk.algorithm':'layered','elk.direction':'DOWN','elk.spacing.nodeNode':'40','elk.layered.spacing.nodeNodeBetweenLayers':'80'},children:graph.nodes.map(n=>{
      const rows=mode==='compact'?0:(showMembers?(mode==='all'?n.members.length:Math.min(4,n.members.length)):0)+(showMethods?(mode==='all'?n.methods.length:Math.min(4,n.methods.length)):0);
      return {id:n.id,width:300,height:80+rows*23+(mode==='compact'?0:50)};
    }),edges:filtered.map(e=>({id:e.id,sources:[e.source],targets:[e.target]}))};
    elk.layout(model).then(result=>{
      if(cancelled)return;
      const positions=new Map(result.children.map(n=>[n.id,{x:n.x,y:n.y}]));
      setNodes(current=>current.map(n=>({...n,position:positions.get(n.id)||n.position})));
      setLayoutError('');requestAnimationFrame(()=>flow.fitView({padding:.15}));
    }).catch(error=>{if(!cancelled)setLayoutError('Automatic layout failed; grid fallback is available. '+error.message)});
    return ()=>{cancelled=true};
  },[mode,showMembers,showMethods,filtered,setNodes,flow.fitView]);
  useEffect(()=>{
    const q=query.toLowerCase().trim();
    setNodes(current=>current.map(n=>({...n,selected:n.id===selected,data:{...n.data,dim:!!(focus&&!neighbors.has(n.id)&&n.id!==selected||q&&![n.data.record.display_name,...n.data.record.members.map(r=>signature(r,false)),...n.data.record.methods.map(r=>signature(r,true))].join(' ').toLowerCase().includes(q))}})));
  },[query,focus,neighbors,selected,nodes.length,mode,showMembers,showMethods,filtered,setNodes]);
  const current=byId.get(selected);
  return <main>
    <header><div><strong>OpenAS · Class Explorer</strong><small> {graph.provenance.diagram||'clang-uml class diagram'}</small></div><span>{graph.nodes.length} elements · {graph.edges.length} relationships</span></header>
    <section className="toolbar"><input aria-label="Search source symbols" placeholder="Search classes, members, methods" value={query} onChange={e=>setQuery(e.target.value)}/><select aria-label="Detail mode" value={mode} onChange={e=>setMode(e.target.value)}><option value="compact">Compact</option><option value="core">Core</option><option value="all">All symbols</option></select><label><input type="checkbox" checked={showMembers} onChange={e=>setMembers(e.target.checked)}/> Members</label><label><input type="checkbox" checked={showMethods} onChange={e=>setMethods(e.target.checked)}/> Methods</label><select aria-label="Relationship type" value={rel} onChange={e=>setRel(e.target.value)}><option value="all">All relationships</option>{[...new Set(graph.edges.map(e=>e.type))].sort().map(t=><option key={t}>{t}</option>)}</select><label><input type="checkbox" checked={focus} onChange={e=>setFocus(e.target.checked)}/> Highlight neighbors</label></section>
    {layoutError&&<p role="status">{layoutError}</p>}
    <div className="workspace"><div className="canvas"><ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} onNodesChange={onNodesChange} onNodeClick={(_,n)=>setSelected(n.id)} nodesConnectable={false} deleteKeyCode={null} fitView minZoom={.05}><Background/><Controls showInteractive={false}/><MiniMap pannable zoomable/></ReactFlow></div>
    <aside>{current?<><small> {current.type} · {current.namespace}</small><h2>{current.display_name}</h2><div className="path">{location(current.source_location)}</div>{current.annotation.summary&&<p><small>AI/user interpretation</small><br/>{current.annotation.summary}</p>}
    {[['Members',current.members,false],['Methods',current.methods,true]].map(([label,rows,isMethod])=><section key={label}><h3>{label} ({rows.length})</h3>{rows.map((r,i)=><div className="symbol" key={i}><code>{signature(r,isMethod)}</code><small>{location(r.source_location)}</small></div>)}</section>)}
    <h3>Relationships</h3>{graph.edges.filter(e=>e.source===selected||e.target===selected).map(e=>{const id=e.source===selected?e.target:e.source;return <button className="relation" key={e.id} onClick={()=>setSelected(id)}>{e.type} · {byId.get(id)?.display_name||id}</button>})}</>:<p>No class elements in this diagram.</p>}</aside></div>
    <footer>Static source relationships, not runtime execution order. Core mode: AI/user-selected indices or a public-first preview. {graph.unresolved.length} unresolved/omitted records. <details><summary>Provenance and unresolved items</summary><pre>{JSON.stringify({provenance:graph.provenance,unresolved:graph.unresolved},null,2)}</pre></details></footer>
  </main>;
}
createRoot(document.getElementById('root')).render(<ReactFlowProvider><Explorer/></ReactFlowProvider>);
