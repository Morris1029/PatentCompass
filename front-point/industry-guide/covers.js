const groups = ['全部','智能制造','交通航天','能源环境','生命健康','材料与建造','原有插画'];
const palettes = {
  teal:['#effaf6','#d3ede5','#298579'], blue:['#f0f5ff','#dce6fb','#5875ae'],
  gold:['#fffaee','#f7e8d1','#af7e4a'], violet:['#f7f4ff','#e8e3f8','#796ca5'],
  sky:['#eff8fd','#dcecf5','#417e97'], sage:['#f6faef','#e3efd6','#638647'],
  peach:['#fff6ef','#f8e5d8','#ab7652'], aqua:['#edfafa','#d5eeee','#358798']
};
const art = [
  ['robot',1,'工业机器人','teal','机械臂 机器人 协作臂 机械手 工业自动化 智能制造 自动化生产线 机械加工 末端执行器 robot','协作机器人末端夹爪设计'],
  ['satellite',2,'卫星通信','blue','卫星通信 北斗 低轨卫星 卫星 星座 通信 天线 通讯 5G 6G 信号传输 无线网络 satellite','低轨卫星通信天线布局'],
  ['battery',3,'电池与储能','teal','固态电池 锂电池 储能 锂离子电池 动力电池 电池 电芯 锂电 电解液 钠离子 超级电容 battery','固态电池界面材料研究'],
  ['biotech',4,'生物医药','violet','基因 生物制药 核酸 生物医药 抗体 蛋白质 生物技术 生物工程 疫苗 药物 医药 制药 DNA RNA biotech','基因检测与核酸诊断专利分析'],
  ['solar',3,'光伏发电','gold','光伏 太阳能 钙钛矿 光伏电池 太阳电池 光伏组件 太阳能电池 TOPCon solar photovoltaic','钙钛矿光伏电池效率提升'],
  ['medical',4,'医疗器械','aqua','医疗影像 磁共振 医疗器械 医学影像 医疗设备 医疗 医用 超声诊断 手术 医学 诊断仪 MRI medical','医疗影像识别与磁共振成像'],
  ['ev',2,'新能源汽车','teal','新能源汽车 充电桩 电动汽车 新能源车 电动汽车充电 智能驾驶 自动驾驶 智能网联 车联网 车载 汽车 充电设施 无人驾驶 电动车 electric_vehicle EV','新能源汽车快充与充电桩技术'],
  ['compute',1,'人工智能与算力','blue','人工智能 大模型 数据中心 神经网络 机器学习 深度学习 云计算 算力 服务器 边缘计算 自然语言处理 生成式智能 算法 数据挖掘 大数据 软件 AI GPT LLM','大模型推理与边缘算力优化'],
  ['rail',2,'轨道交通','blue','高铁 轨道交通 动车 列车 地铁 铁路 铁道 轨道运输 磁悬浮 railway','高速列车制动系统技术演化'],
  ['hydrogen',3,'氢能技术','sky','氢能 燃料电池 储氢 制氢 氢燃料 加氢站 电解水 氢气 氢电解 hydrogen','高压储氢容器安全监测'],
  ['chemical',5,'石油化工','peach','石油化工 精馏 化工 催化剂 反应釜 石油 炼化 催化 化学工程 天然气 炼油 化学合成 petrochemical','精馏塔节能与催化工艺'],
  ['drone',2,'低空飞行','aqua','无人机 旋翼 低空 飞行器 多旋翼 无人飞行 航拍 无人航空 eVTOL drone UAV','无人机自主避障与航线规划'],
  ['material',5,'先进材料','violet','石墨烯 复合材料 新材料 纳米材料 高分子 陶瓷 碳纤维 合金 金属材料 先进材料 材料 graphene','石墨烯复合材料导热性能'],
  ['farm',3,'智慧农业','sage','智慧农业 农业 农作物 灌溉 作物 农机 育种 种植 温室 水稻 牧业 植物工厂 农田 agriculture','智慧农业中的精准灌溉技术'],
  ['printer',1,'增材制造','peach','3D打印 增材制造 三维打印 金属打印 光固化 熔融沉积 3D_printing','金属增材制造喷头结构改进'],
  ['rocket',2,'航空航天','violet','火箭 航天 推进器 航空 飞机 航天器 飞行控制 运载器 发动机 飞行推进 aerospace rocket','可重复使用运载火箭回收技术'],
  ['water',3,'水处理与环保','aqua','水处理 净水 过滤膜 污水 废水 环保 环境治理 海水淡化 水质 环境保护 除污 反渗透 净化 water_treatment','海水淡化反渗透膜技术'],
  ['building',5,'建筑工程','sky','智慧建筑 建筑 楼宇 装配式建筑 绿色建筑 建造 建材 土木 施工 混凝土 桥梁 工程结构 智慧城市 BIM','装配式建筑连接结构优化'],
  ['grid',3,'智能电网','violet','智能电网 输电 变压器 配电 电网 电力 电气工程 特高压 变电站 智能电表 power_grid','特高压输电线路故障检测'],
  ['ship',2,'船舶与海工','sky','船舶 货轮 海洋工程 造船 海工 轮船 船体 航运 海运 码头 集装箱船 潜水器 ship','船舶动力系统与船体减阻'],
  ['optics',1,'光学与视觉','teal','视觉识别 光学 镜头 机器视觉 视觉 图像 相机 摄像头 摄像机 识别 成像 激光 光电 摄影 图像处理 光学系统 vision camera optics','复杂环境下的视觉识别'],
  ['circuit',1,'集成电路','blue','半导体 晶圆 芯片 集成电路 处理器 光刻机 光刻 封装 晶体管 FPGA GPU CPU chip wafer semiconductor','晶圆制造设备技术研究'],
  ['turbine',3,'风力发电','gold','风力发电 风电 风机 风能 风力 风场 能源 新能源 可再生能源 wind_turbine','海上风电机组可靠性分析']
].map(([id,group,label,palette,words,example]) => {
  const keywords = words.split(' ').map(term=>term.replace('_',' '));
  return {id,group,label,palette,keywords,example};
});
const originals = ['optics','circuit','turbine'];
const lookup = id => art.find(item => item.id === id);
const normalize = str => str.normalize('NFKC').toLowerCase().replace(/[\s·_-]/g,'');
function matchTitle(title) {
  const raw = title.normalize('NFKC').toLowerCase();
  const text = normalize(title);
  let match, best = 0;
  for (const item of art) {
    for (const word of item.keywords) {
      const term = normalize(word);
      const hit = /^[a-z0-9]+$/.test(term) && term.length <= 3
        ? new RegExp(`(^|[^a-z0-9])${term}(?![a-z0-9])`).test(raw)
        : text.includes(term);
      if (!hit) continue;
      // Domain terms outrank generic application descriptions.
      const weight = /^(能源|新能源|识别|材料|算法|软件|图像|成像|视觉|医疗|智能制造|AI|发动机|通信)$/.test(word) ? 1 :
        /^(芯片|晶圆|半导体|集成电路|光伏电池|太阳能电池|燃料电池|动力电池|锂离子电池|固态电池|医疗影像|医学影像|风力发电|卫星通信|无人机|3D打印|增材制造)$/.test(word) ? 10 :
        Math.min(8,term.length + 2);
      if (weight > best) { best = weight; match = {item,word}; }
    }
  }
  return match;
}
function hash(text) {
  let value = 2166136261;
  for (const c of text) value = Math.imul(value ^ c.codePointAt(0),16777619);
  return value >>> 0;
}
// Replay creation order, independent of the order of the visible cards.
function allocate(projects) {
  const counts = new Map(art.map(item => [item.id,0]));
  const fallback = new Map(counts);
  const result = [];
  for (const project of [...projects].sort((a,b)=>a.number-b.number)) {
    const hit = matchTitle(project.name);
    let item = hit?.item;
    if (!item) {
      const min = Math.min(...fallback.values());
      const pool = art.filter(t => fallback.get(t.id) === min);
      const previous = result.slice(-2).map(t=>t.item.id);
      const score = t => Number(previous.includes(t.id))*100000 + counts.get(t.id);
      pool.sort((a,b)=>score(a)-score(b));
      const candidates = pool.filter(t=>score(t)===score(pool[0]));
      item = candidates[hash(project.id) % candidates.length];
      fallback.set(item.id,min+1);
    }
    const used = counts.get(item.id);
    counts.set(item.id,used+1);
    result.push({...project,item,word:hit?.word,tone:[0,22,-24][used%3]});
  }
  return result.reverse();
}
function drawing(item,tone=0,zoom=false) {
  const [paper,tint,pen] = palettes[item.palette];
  return `<span class="art" style="--paper:${paper};--tint:${tint};--pen:${pen};filter:hue-rotate(${tone}deg)"><img src="art/${item.id}.svg" alt="${item.label}工程线稿">${zoom ? '<span class="zoom">'+icon('Maximize2',15)+'</span>' : ''}</span>`;
}
let category = 0, visible = [], current;
const belongs = (item,i) => i===0 || (i===6 ? originals.includes(item.id) : item.group===i);
function gallery() {
  const query = normalize($('#filter').value);
  const found = art.filter(t=>[t.label,...t.keywords,t.example].some(word=>normalize(word).includes(query)));
  visible = found.filter(t=>belongs(t,category));
  $('#categories').innerHTML = groups.map((label,i)=>`<button aria-pressed="${category===i}" data-group="${i}">${label}<small>${found.filter(t=>belongs(t,i)).length}</small></button>`).join('');
  $('#grid').innerHTML = visible.map((t,i)=>`<button class="card" data-index="${i}" aria-label="放大查看${t.label}">${drawing(t,0,true)}<span class="caption"><strong>${t.label}</strong><small>${t.keywords.slice(0,3).join(' · ')}</small></span></button>`).join('');
  $('#empty').hidden = !!visible.length;
}
$('#categories').onclick = e=>{
  const target=e.target.closest('button');
  if (target) { category=Number(target.dataset.group); gallery(); $('#categories button[aria-pressed="true"]').focus({preventScroll:true}); }
};
$('#filter').oninput = gallery;
$('#empty button').onclick = ()=>{category=0; $('#filter').value=''; gallery();};
const dialog = $('#detail');
function detail(i) {
  current = (i + visible.length) % visible.length;
  const item = visible[current];
  $('.big').innerHTML = drawing(item);
  $('#industry').textContent = item.label;
  $('#keywords').textContent = '匹配词包括'+item.keywords.slice(0,7).join('、')+'等。';
  $('#example').textContent = item.example;
  $('.controls span').textContent = (current+1)+' / '+visible.length;
  $('.controls').hidden = visible.length < 2;
  if (!dialog.open) dialog.showModal();
}
$('#grid').onclick = e=>{const target=e.target.closest('button');if (target) detail(Number(target.dataset.index));};
$('#close').onclick = ()=>dialog.close();
dialog.onclick = e=>{ if (e.target===dialog) dialog.close(); };
$('#prev').onclick = ()=>detail(current-1);
$('#next').onclick = ()=>detail(current+1);
dialog.onkeydown = e=>{
  if (e.key==='ArrowLeft') detail(current-1);
  if (e.key==='ArrowRight') detail(current+1);
};
$('#use').onclick = ()=>{
  dialog.close();
  $('#project').value=visible[current].example;
  location.hash='preview';
  preview();
};
const storageKey = 'patent-compass-cover-preview-1';
function sampleProject(name,index) {
  return {name,number:index+1,id:'sample-'+(index+1)};
}
const seed = ['robot','biotech','satellite'].map((id,i)=>sampleProject(lookup(id).example,i));
let projects = seed.slice();
try { projects = JSON.parse(localStorage.getItem(storageKey)) || projects; } catch {}
function preview() {
  const name = $('#project').value.trim();
  const list = allocate(name ? [...projects,sampleProject(name,projects.length)] : projects);
  const first = list[0];
  $('#recent').innerHTML = list.slice(0,3).map((p,i)=>`<div class="card">${drawing(p.item,p.tone)}<span class="caption"><strong title="${escapeHTML(p.name)}">${escapeHTML(p.name)}</strong><small>${icon('Folder',14)}${i===0&&name?'正在预览':['已有报告','已有分析','已选数据'][i]}　·　${p.item.label}</small></span></div>`).join('');
  $('#result').textContent = first.word ? `「${first.word}」匹配到「${first.item.label}」。同一领域会轮换相近的配色。` :
    `未匹配到关键词，已为这个项目分配「${first.item.label}」。未匹配项目会轮流用完 23 张封面，再开始下一轮。`;
  const history = name ? list.slice(1) : list;
  $('#all summary').textContent='查看分配记录（'+history.length+'）';
  $('#records').innerHTML = history.map(p=>`<div class="record">${drawing(p.item,p.tone)}<span>${escapeHTML(p.name)}</span><span>${p.item.label}</span><small>${p.word?'关键词 · '+p.word:'固定分配 · '+p.number}</small></div>`).join('');
}
function savePreview() {
  $('#project').value='';
  try { localStorage.setItem(storageKey, JSON.stringify(projects)); } catch {}
  preview();
}
$('#project').oninput = preview;
$('.examples').onclick = e=>{
  if (e.target.matches('button')) { $('#project').value=e.target.textContent; preview(); $('#project').focus(); }
};
$('#try').onsubmit = e=>{
  e.preventDefault();
  const name=$('#project').value.trim();
  if (!name) { $('#project').focus(); return; }
  projects.push(sampleProject(name,projects.length));
  savePreview();
};
$('#unmatched').onclick = ()=>{
  for (const name of ['重点项目','技术路线复核','专项调研']) projects.push(sampleProject(name+' '+(projects.length+1),projects.length));
  savePreview();
};
$('#reset').onclick = ()=>{ projects=seed.slice();savePreview();$('#all').open=false; };
function route() {
  const isPreview=location.hash==='#preview';
  $('#preview').hidden=!isPreview;
  $('#gallery').hidden=isPreview;
  document.querySelectorAll('.switch a').forEach(a=>{
    if (a.hash===(isPreview?'#preview':'#gallery')) a.setAttribute('aria-current','page');
    else a.removeAttribute('aria-current');
  });
  document.title=(isPreview?'首页封面预览':'产业插画库')+' · 专利导航';
  if (isPreview) preview(); else gallery();
  scrollTo(0,0);
}
window.onhashchange=route;
route();
