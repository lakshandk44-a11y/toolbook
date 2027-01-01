const http=require('http'),fs=require('fs'),crypto=require('crypto');
const DIR=__dirname,DB=DIR+'/data/db.json',PIN=process.env.DELETE_PIN||'2331';
fs.mkdirSync(DIR+'/data/backup',{recursive:true});
const hash=(p,s)=>crypto.scryptSync(p,s,32).toString('hex');
const user=(id,name,pass,admin)=>{const salt=crypto.randomBytes(8).toString('hex');return{id,name,salt,hash:hash(pass,salt),admin,devices:[],sessions:{}}};
let db=fs.existsSync(DB)?JSON.parse(fs.readFileSync(DB)):{users:[user('SGH-03','Lakshan',process.env.FIRST_PASS||'2027',true)],items:[],log:[],done:[]};
for(const u of db.users){u.devices=u.devices||(u.device?[u.device]:[]);u.sessions=u.sessions||{};delete u.device;delete u.token}
const norm=v=>{const t=String(v||'').toUpperCase().replace(/[^A-Z0-9]/g,''),m=t.match(/^([A-Z]+)(\d+)$/);return m?m[1]+'-'+String(+m[2]).padStart(2,'0'):t};
const save=()=>{fs.writeFileSync(DB+'.tmp',JSON.stringify(db));fs.renameSync(DB+'.tmp',DB)};
const day=()=>new Date().toLocaleDateString('en-CA',{timeZone:'Asia/Colombo'});
const time=()=>new Date().toLocaleTimeString('en-GB',{timeZone:'Asia/Colombo',hour:'2-digit',minute:'2-digit'});
const backup=()=>{const d=DIR+'/data/backup/';if(fs.existsSync(DB))fs.copyFileSync(DB,d+day()+'.json');fs.readdirSync(d).sort().slice(0,-30).forEach(f=>fs.unlinkSync(d+f))};
setInterval(backup,36e5);save();backup();
const find=n=>db.items.find(i=>i.name.toLowerCase()===String(n).trim().toLowerCase());
const must=(c,m)=>{if(!c)throw Error(m)};
const num=v=>{v=Number(v);must(Number.isFinite(v)&&v>=0,'Wrong number');return v};
const fails={},grants={},ADMIN_PIN=process.env.ADMIN_PIN||PIN,THEMES=['bubbles','lines','ocean','sunset','forest'];
const person=(u,id)=>{const x=db.users.find(x=>x.id===id);must(x,'No user');must(!x.admin||u.admin,'Only the admin account can change this');return x};
function guard(k){const f=fails[k];must(!f||f.n<5||Date.now()-f.t>6e5,'Too many tries. Wait 10 minutes.')}
const bad=k=>{const f=fails[k]||{n:0,t:0};fails[k]={n:Date.now()-f.t>6e5?1:f.n+1,t:Date.now()}};
const pin=(b,u)=>{guard('pin'+u.id);if(b.pin!==PIN){bad('pin'+u.id);throw Error('Wrong PIN')}delete fails['pin'+u.id]};
const line=(u,type,ref,site,name,qty,date)=>db.log.push({type,ref,site,name,qty,date,time:time(),by:u.name,uid:u.id});
// Average daily use from MR issues in the last 30 days (never divided by less than 3 days)
function plan(i,lead){const t=Date.parse(day()),out=db.log.map(l=>({l,age:(t-Date.parse(l.date))/864e5})).filter(x=>x.l.type==='OUT'&&x.l.name===i.name&&x.age>=0&&x.age<30);
 const span=Math.max(3,...out.map(x=>x.age+1)),use=out.length?out.reduce((a,x)=>a+x.l.qty,0)/span:(i.daily||0);
 const days=use?Math.floor(i.qty/use):null,min=i.min||0;
 const level=i.qty<=0?'out':(i.qty<=min||(days!==null&&days<=lead))?'order':((min&&i.qty<=min*1.5)||(days!==null&&days<=lead*2))?'soon':'ok';
 return{...i,use:Math.round(use*10)/10,days,level,manual:!out.length&&!!i.daily}}
const api={
 plan(b){const i=find(b.name);must(i,'Item not found');i.min=num(b.min);i.daily=num(b.daily);return{}},
 lead(b,u,c){must(c.admin,'Admin only');db.lead=Math.max(1,num(b.days));return{}},
 state:(b,u,c)=>({me:{id:u.id,name:u.name,admin:c.admin},theme:db.theme||'bubbles',today:day(),lead:db.lead||7,items:db.items.map(i=>plan(i,db.lead||7)),log:db.log.filter(l=>l.date===(b.date||day())),
  users:c.admin?db.users.map(x=>({id:x.id,name:x.name,admin:x.admin,devices:x.devices.map(d=>({id:d,here:d===c.device,...(x.info||{})[d]}))})):[]}),
 elevate(b,u,c){guard('adm'+u.id);if(b.pin!==ADMIN_PIN){bad('adm'+u.id);throw Error('Wrong admin PIN')}grants[c.token]=Date.now()+6e5;return{}},
 theme(b,u,c){must(c.admin,'Admin only');must(THEMES.includes(b.theme),'Unknown theme');db.theme=b.theme;return{}},
 setpass(b,u,c){must(c.admin,'Admin only');const x=person(u,b.id);must(String(b.pass).length>=4,'Password needs 4 or more');x.salt=crypto.randomBytes(8).toString('hex');x.hash=hash(String(b.pass),x.salt);x.sessions=x===u?{[c.device]:c.token}:{};return{}},
 deluser(b,u,c){must(c.admin,'Admin only');const x=person(u,b.id);must(!x.admin,'The admin cannot be removed');db.users.splice(db.users.indexOf(x),1);return{}},
 backup(b,u,c){must(c.admin,'Admin only');return{items:db.items,log:db.log}},
 receive(b,u){if(db.done.includes(b.key))return{};
  const rows=b.rows.map(r=>({name:String(r.name).trim(),qty:num(r.qty)})).filter(r=>r.name&&r.qty>0);must(rows.length,'Add an item and qty');
  for(const r of rows){let i=find(r.name);if(!i)db.items.push(i={name:r.name,qty:0,min:0});i.qty+=r.qty;line(u,'IN','','',i.name,r.qty,day())}
  db.done=[...db.done,b.key].slice(-500);return{}},
 mr(b,u,c){must(c.admin,'Admin only');const left={};const date=b.date||day();
  const result=b.rows.map(r=>{const[ref,site,name,q]=r.map(x=>String(x||'').trim()),qty=Number(q),i=find(name);
   if(!ref||!(qty>0))return'Bad row';if(!i)return'Unknown item';
   if(db.log.some(l=>l.type==='OUT'&&l.ref===ref&&l.site===site&&l.name===i.name))return'Already entered';
   left[i.name]??=i.qty;if(qty>left[i.name])return'Not enough stock';left[i.name]-=qty;
   if(!b.dry){i.qty-=qty;line(u,'OUT',ref,site,i.name,qty,date)}return'OK'});return{result}},
 edit(b,u){pin(b,u);const i=find(b.old);must(i,'Item not found');
  if(b.remove){db.items.splice(db.items.indexOf(i),1);return{}}
  const n=String(b.name).trim(),o=find(n);must(n&&(!o||o===i),'Use another name');
  const qty=num(b.qty),min=num(b.min),old=i.name;db.log.forEach(l=>{if(l.name===old)l.name=n});
  if(qty!==i.qty)line(u,'EDIT','','',n,qty-i.qty,day());Object.assign(i,{name:n,qty,min});return{}},
 adduser(b,u,c){must(c.admin,'Admin only');const id=norm(b.id);must(id&&b.name&&String(b.pass).length>=4,'Fill all, password 4+');must(!db.users.some(x=>x.id===id),'Already there');db.users.push(user(id,String(b.name),String(b.pass),false));return{}},
 unlock(b,u,c){must(c.admin,'Admin only');const x=person(u,b.id);x.devices=x.devices.filter(d=>d!==b.device);delete x.sessions[b.device];return{}}
};
function login(b){const id=norm(b.id),d=String(b.device||'');guard(id);const u=db.users.find(x=>x.id===id);
 if(!u||hash(String(b.pass),u.salt)!==u.hash){bad(id);throw Error('Wrong username or password')}
 must(d,'No device id');
 // The admin's own phone and PC may open any account; everyone else is tied to one device
 const boss=db.users.some(x=>x.admin&&x.devices.includes(d));
 if(!boss&&!u.devices.includes(d)){must(u.devices.length<(u.admin?2:1),'This user is locked to another device');u.devices.push(d)}
 delete fails[id];const token=crypto.randomBytes(24).toString('hex');u.sessions[d]=token;u.info={...u.info,[d]:{label:String(b.label||'Device').slice(0,30),time:day()+' '+time()}};return{token}}
const types={'/':['index.html','text/html'],'/manifest.json':['manifest.json','application/json'],'/icon.svg':['icon.svg','image/svg+xml']};
http.createServer((q,s)=>{
 const f=types[q.url.split('?')[0]];
 if(q.method==='GET'&&f){s.writeHead(200,{'content-type':f[1]+';charset=utf-8'});return s.end(fs.readFileSync(DIR+'/public/'+f[0]))}
 const name=q.url.replace('/api/','');
 if(q.method!=='POST'||!(name==='login'||name==='look'||Object.hasOwn(api,name))){s.writeHead(404);return s.end()}
 let body='';q.on('data',d=>{body+=d;if(body.length>2e5)q.destroy()});
 q.on('end',()=>{let code=200,out;try{const b=JSON.parse(body||'{}');
   if(name==='login')out=login(b);else if(name==='look')out={theme:db.theme||'bubbles'};else{const t=q.headers.authorization,u=db.users.find(x=>t&&Object.values(x.sessions).includes(t));if(!u){code=401;throw Error('Please log in')}const device=Object.keys(u.sessions).find(d=>u.sessions[d]===t);out=api[name](b,u,{token:t,device,admin:u.admin||grants[t]>Date.now()})}
   if(!['state','look','backup'].includes(name))save()}catch(e){if(code===200)code=400;out={error:e.message}}
  s.writeHead(code,{'content-type':'application/json'});s.end(JSON.stringify(out))})
}).listen(process.env.PORT||3400,'127.0.0.1');
