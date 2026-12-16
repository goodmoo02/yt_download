const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const storage={}, callbacks={}, grants=new Set(), queued=[];
let current={id:17,active:true,url:"https://www.njav.com/ko/xvideos/example"};
const listener=name=>({addListener:cb=>callbacks[name]=cb});
const chrome={
  runtime:{getURL:f=>"chrome-extension://in-test/"+f,onMessage:listener("msg")},
  storage:{session:{get:async name=>name===null?structuredClone(storage):{[name]:structuredClone(storage[name])},set:async values=>Object.assign(storage,structuredClone(values)),remove:async k=>delete storage[k]}},
  permissions:{onAdded:listener("allow"),contains:async({origins})=>origins.every(x=>grants.has(x))},
  tabs:{get:async()=>({...current}),onUpdated:listener("update"),onRemoved:listener("close")}
};
const ctx={chrome,URL,api:async()=>({done:[]}),setTimeout,Date};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(__dirname+"/../extension/quick-download.js","utf8"),ctx);
const direct={frameId:4,documentId:"main",seconds:5760,width:1280,height:720,playing:true,visible:true,exact:"A",source:"https://sample.playfree.cyou"};
let scan=s=>{s.seen.players=[direct];s.items=[{id:"A",url:"https://cdn.example/direct.mp4",format:"MP4",contexts:[direct]}]};
let live;
ctx.installQuickDownload({pageID:async str=>str,serial:async(id,f)=>f(live),save:(id,s)=>live=s,rescan:async(id,s)=>scan(s),
  groupVariants:async()=>{},sameFrame:(a,b)=>a.documentId===b.documentId,inFrame:async()=>true,
  webVideoId:async()=> "stub",queueSelection:async(t,items)=>{queued.push(...items);return {added:true}}});
const ask=(token,origins=[],action="begin")=>new Promise(resolve=>callbacks.msg({type:"quick",tabId:current.id,page:current.url,action,token,origins},{url:chrome.runtime.getURL("popup.html")},resolve));
(async()=>{
 const origins=["https://*.playfree.cyou/*","https://*.playrandom.click/*","https://helvid.com/*"];
 const initial=scan;
 scan=s=>{s.seen.players=[]};
 assert.deepEqual(Array.from((await ask("",[],"prepare")).state.origins),origins);
 scan=initial;
 assert.equal((await ask("a",origins)).state.phase,"permission");
 assert.equal(queued.length,0);
 grants.add(origins[0]);
 await callbacks.allow({origins:[origins[0]]});
 assert.equal(queued.length,0);
 grants.add(origins[1]);
 grants.add(origins[2]);
 await callbacks.allow({origins:[origins[1]]});
 assert.equal(queued.length,1);
 assert.equal((await ask("a",origins)).state.phase,"queued");
 assert.equal(queued.length,1);
 assert.equal(live,null);
 grants.clear();
 await ask("b",origins);await ask("b",[],"cancel");
 origins.forEach(p=>grants.add(p));await callbacks.allow({origins});
 assert.equal(queued.length,1);
 grants.clear();await ask("c",origins);await callbacks.update(current.id,{status:"loading"});
 origins.forEach(p=>grants.add(p));await callbacks.allow({origins});
 assert.equal(queued.length,1);
 scan=s=>{s.seen.encrypted=true;s.seen.players=[direct]};
 assert.equal((await ask("d")).state.phase,"error");
 assert.equal(queued.length,1);
 console.log("PASS: permission resume without popup, no duplicate clicks, cancellation, navigation, protected player.");
 current.url="https://new.example.org/movies/42";
 const movie={...direct,playing:false,area:640*360,source:"https://embed.example.org"};
 const smaller={...movie,exact:"B",width:340,height:190,playing:true,seconds:12,area:200*120};
 const queueSize=queued.length;
 const list=(...players)=>s=>{
   s.seen.players=players;
   s.items=players.map(p=>({id:p.exact,url:"https://media.example.org/"+p.exact+".mp4",format:"MP4",contexts:[p]}));
 };
 scan=list(smaller,movie);
 assert.equal((await ask("rank")).state.phase,"queued");
 assert.equal(queued.at(-1).id,"A");
 scan=list({...smaller,seconds:7200,ad:true},{...smaller,preview:true,seconds:6400},movie);
 assert.equal((await ask("notads")).state.phase,"queued");
 assert.equal(queued.at(-1).id,"A");
 scan=list({...smaller,seconds:9});
 assert.equal((await ask("short")).state.phase,"queued");
 assert.equal(queued.at(-1).id,"B");
 scan=list(movie,{...movie,exact:"B"});
 assert.equal((await ask("tie")).state.phase,"choose");
 const frame={player:true,pattern:"https://embed.example.org/*",area:640*360};
 scan=s=>{s.seen.players=[smaller];s.seen.frames=[frame]};
 const hint=await ask("",[],"prepare");
 assert.deepEqual(Array.from(hint.state.origins),[frame.pattern]);
 assert.equal((await ask("grantframe",[frame.pattern])).state.phase,"permission");
 grants.add(frame.pattern);
 scan=list(movie);
 await callbacks.allow({origins:[frame.pattern]});
 assert.equal(queued.at(-1).id,"A");
 assert.equal(queued.length,queueSize+4);
 scan=s=>{s.seen.players=[{...movie,exact:null,blob:true}];s.seen.servers=[{...movie,host:"cdn.example.org",count:5}]};
 const cdn=await ask("",[],"prepare");
 assert.deepEqual(Array.from(cdn.state.origins),["https://cdn.example.org/*"]);
 assert.equal((await ask("rogue",["https://*/*"])).ok,false);
 assert.equal((await ask("deferred")).state.phase,"grant");
 scan=s=>{s.seen.players=[];s.seen.frames=[frame,{...frame,pattern:"https://two.example.org/*"}]};
 assert.equal((await ask("frame-tie")).state.phase,"choose");
 console.log("PASS: unknown sites, main vs short autoplay, ad and preview, short film, tie, frame and server permissions, wildcard rejected.");
})()
