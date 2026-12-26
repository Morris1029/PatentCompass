const findChapter = id => chapters.find(t=>t.id===id);
const directory=$('#modules'), page=$('#page'), field=$('#find'), results=$('#matches');
const tasks = [
  ['导入 Excel 或添加 Word 资料','data'],
  ['按关键词查专利、核对摘要','search'],
  ['比较技术路线的年度变化','evolution'],
  ['查看主要申请人和所在地区','subjects'],
  ['引用报告原文，向助手追问','assistant'],
  ['修改报告、导出 Word','report'],
  ['找回已有报告和历史版本','library']
];
directory.innerHTML=chapters.map(c=>
  (c.group?`<h2>${c.group}</h2>`:'')+`<a href="#${c.id}">${icon(c.icon,17)}${c.label}</a>`
).join('');
function toggleMenu(open) {
  directory.classList.toggle('open',open);
  $('.shade').hidden=!open;
  $('#menu').setAttribute('aria-expanded',String(open));
  $('#menu').setAttribute('aria-label',open?'关闭模块目录':'打开模块目录');
  $('#menu').innerHTML=icon(open?'X':'Menu',20);
  if (open) {
    closeSearch();
    revealActive();
    directory.querySelector('[aria-current]').focus({preventScroll:true});
  }
}
$('#menu').onclick=()=>toggleMenu(!directory.classList.contains('open'));
$('.shade').onclick=()=>toggleMenu(false);
function revealActive() {
  const link=directory.querySelector('[aria-current]');
  if (link && (link.offsetTop < directory.scrollTop+8 || link.offsetTop+link.offsetHeight > directory.scrollTop+directory.clientHeight-10)) {
    directory.scrollTop=link.offsetTop-directory.clientHeight/2;
  }
}
function topicLink(id) {
  return `<a class="link" href="#${id}">${findChapter(id).label}${icon('ArrowRight',15)}</a>`;
}
function pager(chapter,direction) {
  if (!chapter) return '';
  const next=direction==='next';
  return `<a href="#${chapter.id}" rel="${direction}"><small>${next?'下一篇':'上一篇'}</small>
    <span>${next?'':icon('ArrowLeft',16)}${chapter.label}${next?icon('ArrowRight',16):''}</span></a>`;
}
let active;
function article(c) {
  const first=c.id==='start';
  const index=chapters.indexOf(c);
  const visual=first?'<img alt="" src="art/flight.svg">':'';
  const crumb=c.path?`<div class="crumb">${icon(c.icon,17)}${c.path.split(' / ').join(' <b>/</b> ')}</div>`:'';
  const stepList = c.steps.map(([title,body,link],i)=>`<li><span>${i+1}</span><div><h3>${title}</h3><p>${body}${link?topicLink(link):''}</p></div></li>`).join('');
  const extra=first?`<section id="tasks"><h2>按任务查找</h2><div class="tasks">${tasks.map(([title,id])=>`<a href="#${id}">${title}<span>${findChapter(id).label}</span>${icon('ChevronRight',16)}</a>`).join('')}</div></section>`:
    `<section id="example" class="example"><h2>${icon('Lightbulb',18)}${c.prompt?'试试这样问':'使用提示'}${c.prompt?'<button id="copy">'+icon('Copy',15)+'复制</button>':''}</h2><p>${c.prompt||c.note}</p></section>`;
  return `<div class="hero ${first?'start':''}" id="top">${crumb}<h1>${c.label}</h1><p>${c.intro}</p>${visual}</div>
    <section id="steps"><h2>${first?'三步完成第一次研究':'操作步骤'}</h2><ol class="steps">${stepList}</ol></section>
    ${extra}
    <section id="faq"><h2>常见问题</h2>${c.faq.map(([question,answer])=>`<details><summary>${question}${icon('ChevronDown',17)}</summary><p>${answer}</p></details>`).join('')}</section>
    <nav class="next" aria-label="翻页">${pager(chapters[index-1],'prev')}${pager(chapters[index+1]||chapters[0],'next')}</nav>`;
}
async function copyPrompt() {
  const button=$('#copy');
  try {
    await navigator.clipboard.writeText(active.prompt);
    button.innerHTML=icon('Check',15)+'已复制';
  } catch {
    const range=document.createRange(), selection=getSelection();
    range.selectNodeContents($('#example p'));
    selection.removeAllRanges();
    selection.addRange(range);
    button.textContent='请手动复制';
  }
  setTimeout(()=>button.innerHTML=icon('Copy',15)+'复制',1900);
}
function highlight() {
  const anchors=[...document.querySelectorAll('#outline a')];
  if (!anchors.length) return;
  const last=window.scrollY>0 && document.documentElement.scrollHeight-window.innerHeight-window.scrollY<2;
  let index=last?anchors.length-1:0;
  if (!last) anchors.forEach((link,i)=>{ if (document.getElementById(link.dataset.target).getBoundingClientRect().top<=120) index=i; });
  const requested=anchors.findIndex(link=>link.dataset.target===location.hash.split('/')[1]);
  if (requested>=0 && (last||window.scrollY===0) && document.getElementById(anchors[requested].dataset.target).getBoundingClientRect().top>=70) index=requested;
  anchors.forEach((link,i)=>{
    if (i===index) link.setAttribute('aria-current','location');else link.removeAttribute('aria-current');
  });
}
function route() {
  closeSearch();
  toggleMenu(false);
  const [id,anchor,question] = location.hash.slice(1).split('/');
  const c=findChapter(id)||chapters[0];
  if (c!==active) {
    active=c;
    page.innerHTML=article(c);
    document.title=c.label+' · 专利导航使用指南';
    if (c.prompt) $('#copy').onclick=copyPrompt;
    const links=[['top',c.label],['steps',c.id==='start'?'三步完成研究':'操作步骤'],c.id==='start'?['tasks','按任务查找']:['example',c.prompt?'试试这样问':'使用提示'],['faq','常见问题']];
    $('#outline').innerHTML=links.map(([key,title])=>`<a data-target="${key}" href="#${c.id}/${key}">${title}</a>`).join('');
    directory.querySelectorAll('a').forEach(link=>{
      if (link.hash==='#'+c.id) link.setAttribute('aria-current','page');else link.removeAttribute('aria-current');
    });
    revealActive();
  }
  if (anchor && [...page.querySelectorAll('section')].some(t=>t.id===anchor)) {
    page.querySelector('#'+anchor).scrollIntoView();
    if (anchor==='faq') {
      const detail=page.querySelectorAll('details')[Number(question)||0] || page.querySelector('details');
      detail.open=true;
      detail.scrollIntoView({block:'nearest'});
    }
  } else scrollTo(0,0);
  page.focus({preventScroll:true});
  highlight();
}
window.onhashchange=route;
window.addEventListener('scroll',highlight,{passive:true});
document.addEventListener('click',e=>{
  const link=e.target.closest('a');
  if (link && link.hash && location.hash===link.hash && !e.metaKey && !e.ctrlKey) { e.preventDefault(); route(); }
  if (!e.target.closest('.search')) closeSearch();
  if (link && directory.contains(link)) toggleMenu(false);
});
let chosen=0;
function closeSearch() {
  results.hidden=true;
  field.setAttribute('aria-expanded','false');
  field.removeAttribute('aria-activedescendant');
}
const simplify=text=>text.toLowerCase().replace(/[\s「」]/g,'');
function selectResult(index) {
  const rows=results.querySelectorAll('a');
  if (!rows.length) return;
  chosen=(index+rows.length)%rows.length;
  rows.forEach((row,i)=>row.setAttribute('aria-selected',String(i===chosen)));
  field.setAttribute('aria-activedescendant',rows[chosen].id);
  rows[chosen].scrollIntoView({block:'nearest'});
}
const synonyms = {
  new:'上传Word 添加附件 上传文档 新建项目 开始研究',
  projects:'查找项目 切换项目 删除项目 搜索对话',
  data:'上传Excel 上传专利 上传文件 导入数据 修改范围 选择数据',
  search:'检索专利 搜专利 查专利 检索申请号 查看原文 查看摘要',
  assistant:'边读边问 追问原文 侧边助手 引用到主对话',
  evolution:'趋势分析 年度变化 增长趋势',
  subjects:'竞争对手 地域分布 申请人排名',
  analysis:'技术对比 技术路线比较 技术路线对比 分析图表',
  report:'下载报告 报告下载 导出报告 导出Word 保存报告 修改报告 生成报告 编辑报告 恢复报告 版本对比',
  library:'找回报告 查找报告 找报告 历史报告',
  status:'任务进度 任务失败 运行状态'
};
function searchGuide() {
  const query=simplify(field.value).replace(/^(如何|怎么|怎样|在哪里|我想|想要)/,'').replace(/[?？]$/,'');
  if (!query) { closeSearch();return; }
  const found=[];
  for (const c of chapters) {
    const parts=[['',c.label],['',c.intro],['',c.path||''],
      ...tasks.filter(([_,id])=>id===c.id).map(([task])=>['',task]),
      ...c.steps.map(([title,body])=>['/steps',title+' '+body]),
      ['/example',c.note||c.prompt||''], ...c.faq.map((pair,i)=>['/faq/'+i,pair.join(' ')])];
    const hit=parts.find(([_,text])=>simplify(text).includes(query));
    const related=synonyms[c.id]?.split(' ').some(phrase=>simplify(phrase).includes(query));
    if (hit||related) found.push({
      c,section:hit?.[0]??'/steps',text:!hit||hit[1]===c.label?c.intro:hit[1],
      rank:hit?.[1]===c.label?0:related?1:2
    });
  }
  results.innerHTML=found.sort((a,b)=>a.rank-b.rank).map(({c,section,text},i)=>
    `<a id="match-${i}" role="option" href="#${c.id}${section}">${icon(c.icon)}<span><strong>${c.label}</strong><small>${text}</small></span></a>`
  ).join('')||'<p>没有找到相关说明。试试「检索」「报告」或「数据」。</p>';
  results.hidden=false;
  field.setAttribute('aria-expanded','true');
  field.removeAttribute('aria-activedescendant');
  selectResult(0);
}
field.onfocus=()=>{toggleMenu(false);searchGuide();};
field.oninput=searchGuide;
field.onkeydown=e=>{
  if (e.isComposing || results.hidden) return;
  if (['ArrowDown','ArrowUp'].includes(e.key)) { e.preventDefault();selectResult(chosen+(e.key==='ArrowDown'?1:-1)); }
  if (e.key==='Enter') {e.preventDefault();results.querySelector('[aria-selected=true]')?.click();}
};
results.onclick=e=>{if (e.target.closest('a')) {field.value='';closeSearch();field.blur();}};
document.addEventListener('keydown',e=>{
  if (e.key==='Escape') {
    if (directory.classList.contains('open')) { toggleMenu(false);$('#menu').focus(); }
    if (!results.hidden) { e.preventDefault();closeSearch(); }
  }
  if (e.key==='/' && document.activeElement!==field && !e.ctrlKey && !e.metaKey) {e.preventDefault();field.focus();}
});
route();
