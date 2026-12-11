"""The Spend page uses the selected time window for compute amounts."""
import pathlib
import shutil
import subprocess

node = shutil.which("node")
if node is None:
    print("SKIP: node is unavailable")
    raise SystemExit(0)
page = (pathlib.Path(__file__).resolve().parents[1] / "board/spend.html").read_text()
script = page.split("<main><script>", 1)[-1] if "<main><script>" in page else page.split("</main><script>", 1)[1]
script = script.split("</script>", 1)[0]
probe = r'''
const els = {};
const document = {body:{classList:{toggle(){}}}, getElementById(id){return els[id] ||= {innerHTML:'',textContent:''}}};
const localStorage = {getItem(){return '{}'},setItem(){}};
const fetch = () => new Promise(()=>{});
const setInterval = () => {};
''' + script + r'''
const row = {n:1,title:'example',chain:'',state:'OPEN',tok:10,today:5,usd:4,usd_today:1,
  compute_usd:20,compute_usd_today:2,compute_unknown:1,compute_unknown_today:0,
  runs:2,missing:0,unpriced:0,compute_runs:2,compute_stages:[],models:{},last:'2026-01-01',issues:[2]};
const issue = {n:2,title:'issue',state:'OPEN',tok:10,today:5,usd:4,usd_today:1,
  compute_usd:20,compute_usd_today:2,compute_unknown:1,compute_unknown_today:0,prs:[1],build:0};
D={compute_enabled:true,prs:[row],issues:[issue],days:[],models:[],today:5,total:10,usd_today:1,usd:4,
   compute_usd_today:2,compute_usd:null,compute_unknown_today:0,compute_unknown:1,since:'date',rates:{},runs:2,unpriced:0};
P.win='today'; paint();
for (const id of ['prs','iss']) if (!els[id].innerHTML.includes('compute $2.00')) throw Error(id+' today: '+els[id].innerHTML);
P.win='all'; paint();
for (const id of ['prs','iss']) if (!els[id].innerHTML.includes('compute unknown')) throw Error(id+' all: '+els[id].innerHTML);
'''
subprocess.run([node, "-e", probe], check=True)
print("issue 84 compute window: PASS")
