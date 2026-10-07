'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="review-token"]').content;
const feedbackChoices = new Map();
let day = '', selected = '', selectedNote = '', days = [], current = null, generation = 0, busy = false, job = {};
let favourites = [], favouritesView = false, contentHTML = null;
const pendingFavourites = new Set();
let titleSearchTimer, titleSearchGeneration = 0;
const today = new Intl.DateTimeFormat('en-CA', {timeZone:'Europe/Paris', year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
function el(tag, text, cls) { const n=document.createElement(tag); if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n; }
async function api(path, body) {
  const r=await fetch(path, body===undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json','X-Review-Token':token},body:JSON.stringify(body)});
  const data=await r.json(); if(!r.ok)throw new Error(data.error || 'Request failed.');return data;
}
function notice(message, error=false){$('notice').textContent=message;$('notice').className=error?'error':'';$('notice').hidden=false;}
function route(d, key='', note=''){location.hash=new URLSearchParams({day:d,...(key?{paper:key}:note?{note}:{})}).toString();}
function sourceHash(source){return '#'+new URLSearchParams({day:source.day,...(source.key?{paper:source.key}:{note:source.note})});}
function renderMath(root){
  for(const node of root.querySelectorAll('.tex-math')){
    const source=node.textContent,displayMode=node.dataset.mathDisplay==='true';
    try{
      // Render through the DOM API; scripts and external resources in TeX stay disabled.
      katex.render(source,node,{displayMode,throwOnError:true,trust:false,strict:'ignore',maxSize:20,maxExpand:1000});
    }catch{
      const delimiter=displayMode?'$$':'$';node.textContent=delimiter+source+delimiter;node.classList.add('math-error');node.title='This equation could not be typeset. Showing the original LaTeX.';
    }
  }
}
function closeTitleSearch(){clearTimeout(titleSearchTimer);++titleSearchGeneration;$('title-search-panel').hidden=true;}
async function searchTitles(){
  clearTimeout(titleSearchTimer);const version=++titleSearchGeneration,q=$('title-query').value.trim();
  if(!q){closeTitleSearch();return;}
  $('title-search-panel').hidden=false;$('title-search-results').replaceChildren();$('title-search-status').textContent='Searching all reading days…';
  try{
    const data=await api('/api/search?'+new URLSearchParams({q}));if(version!==titleSearchGeneration)return;
    $('title-search-status').textContent=data.total?`${data.total} ${data.total===1?'match':'matches'} across all days${data.total>data.results.length?` · Showing the first ${data.results.length}; refine your title to narrow the list.`:''}`:'No matching titles. Try another word from the title.';
    for(const item of data.results){
      const row=el('div',undefined,'title-search-result'),a=el('a',item.title,'title-search-link');a.href=sourceHash(item.sources[0]);a.onclick=closeTitleSearch;
      const meta=el('div',undefined,'title-search-meta');
      for(const source of item.sources){const link=el('a',`${source.note?'Personal note':'Daily reading'} · ${source.day}`);link.href=sourceHash(source);if(source.note)link.title=source.title;link.onclick=closeTitleSearch;meta.append(link);}
      row.append(a,meta);$('title-search-results').append(row);
    }
  }catch(error){if(version===titleSearchGeneration)$('title-search-status').textContent=error.message+' Try searching again.';}
}
function favouriteButton(item){
  const button=el('button',undefined,'favourite-toggle');button.type='button';button.dataset.favouriteId=item.favourite_id;button.dataset.title=item.title;
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
  const path=document.createElementNS('http://www.w3.org/2000/svg','path');path.setAttribute('d','m12 3 2.78 5.63 6.22.91-4.5 4.38 1.06 6.19L12 17.19l-5.56 2.92 1.06-6.19L3 9.54l6.22-.91Z');svg.append(path);button.append(svg);
  button.onclick=()=>toggleFavourite(item.favourite_id);return button;
}
function syncStars(){
  const saved=new Set(favourites.map(f=>f.id));
  for(const item of [...(current?.papers||[]),...(current?.notes||[])])item.favourite=saved.has(item.favourite_id);
  for(const button of document.querySelectorAll('.favourite-toggle')){
    const on=saved.has(button.dataset.favouriteId),label=`${on?'Remove from':'Add to'} favourites: ${button.dataset.title}`;
    button.setAttribute('aria-pressed',String(on));button.setAttribute('aria-label',label);button.title=label;button.disabled=pendingFavourites.has(button.dataset.favouriteId);
  }
  $('favourite-count').textContent=favourites.length;
}
async function toggleFavourite(id){
  if(pendingFavourites.has(id))return;
  const favourite=!favourites.some(f=>f.id===id);pendingFavourites.add(id);++generation;syncStars();
  try{const result=await api('/api/favourite',{id,favourite});++generation;favourites=result.favourites;notice(favourite?'Added to favourites.':'Removed from favourites.');if(favouritesView)drawFavourites();}
  catch(e){notice(e.message,true);}
  finally{pendingFavourites.delete(id);syncStars();if(!pendingFavourites.size)await load().catch(e=>notice(e.message,true));}
}
function drawFavourites(){
  const list=$('favourite-list'),q=$('favourite-search').value.toLowerCase().trim();list.replaceChildren();
  const matches=favourites.filter(f=>[f.title,...f.sources.map(s=>s.title+' '+s.day)].join(' ').toLowerCase().includes(q));
  if(!matches.length){const empty=el('div',undefined,'favourites-empty');empty.append(el('span','☆','empty-star'),el('h2',favourites.length?'No matching favourites':'Your favourites start here'),el('p',favourites.length?'Try another title, note or reading date.':'Click a yellow star beside any daily paper or personal note to keep it here.'));list.append(empty);}
  for(const f of matches){
    const card=el('article',undefined,'favourite-card'),body=el('div',undefined,'favourite-body'),heading=el('h2');
    if(f.sources.length){const a=el('a',f.title);a.href=sourceHash(f.sources[0]);heading.append(a);}else heading.textContent=f.title;
    body.append(el('span',f.id.startsWith('note:')?'PERSONAL NOTE':'PAPER','eyebrow'),heading);
    const sources=el('div',undefined,'favourite-sources');
    for(const source of f.sources){const a=el('a',`${source.note?'Personal note':'Daily reading'} · ${source.day}`);a.href=sourceHash(source);if(source.note)a.title=source.title;sources.append(a);}
    if(!f.sources.length)sources.append(el('span','The original reading entry is no longer available.'));
    if(f.url){try{const url=new URL(f.url);if(url.protocol==='https:'&&!url.username&&!url.password){const a=el('a','Open paper ↗');a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';sources.append(a);}}catch{}}
    body.append(sources);card.append(body,favouriteButton({favourite_id:f.id,title:f.title}));list.append(card);
  }
  syncStars();
}
function decorateContent(){
  if(selected||selectedNote){
    const item=selected?current.papers.find(p=>p.key===selected):current.notes.find(n=>n.id===selectedNote),heading=$('content').querySelector('h1');
    if(item&&heading&&!heading.querySelector('.favourite-toggle'))heading.append(favouriteButton(item));
  }else{
    for(const heading of $('content').querySelectorAll('h2,h3')){
      if(heading.querySelector('.favourite-toggle'))continue;
      for(const link of heading.querySelectorAll('a[href^="#"]')){const hash=new URLSearchParams(link.getAttribute('href').slice(1));if(hash.get('day')!==day)continue;
        const item=hash.has('paper')?current.papers.find(p=>p.key===hash.get('paper')):current.notes.find(n=>n.id===hash.get('note'));
        if(item){heading.append(favouriteButton(item));break;}
      }
    }
  }
  syncStars();
}
function displayJob(j){job=j;$('job').hidden=j.status==='idle';$('job').textContent=j.status==='running' ? `Reading papers for ${j.day}… You can browse the notes as they update. Review actions become available when analysis finishes.` : j.message||'';$('analyze').disabled=busy||j.status==='running'||!day;}
function drawDays(){
  const hadTabFocus=document.activeElement?.getAttribute('role')==='tab';
  $('date-count').textContent=`${days.length} reading days`;$('days').replaceChildren();
  for(const d of days){const dt=new Date(d+'T12:00:00'),b=el('button',undefined,'day');b.role='tab';b.setAttribute('aria-selected',String(d===day&&!favouritesView));b.tabIndex=d===day?0:-1;b.append(el('small',dt.toLocaleDateString('en-GB',{weekday:'short',year:'numeric'})),el('span',dt.toLocaleDateString('en-GB',{day:'numeric',month:'short'})));b.onclick=()=>route(d);b.onkeydown=e=>{if(['ArrowLeft','ArrowRight','Home','End'].includes(e.key)){e.preventDefault();let i=days.indexOf(d);i=e.key==='Home'?0:e.key==='End'?days.length-1:(i+(e.key==='ArrowRight'?1:-1)+days.length)%days.length;route(days[i]);}};$('days').append(b);if(hadTabFocus&&d===day)b.focus({preventScroll:true});}
}
function drawList(){
  $('paper-list').replaceChildren();if(!current)return;
  $('paper-count').textContent=`${current.papers.length} papers · ${current.notes.length} notes`;
  const q=$('search').value.toLowerCase();
  for(const p of current.papers.filter(p=>p.title.toLowerCase().includes(q))){const row=el('div',undefined,'paper-row'),b=el('button',undefined,'paper-item'+(p.key===selected?' selected':''));b.setAttribute('aria-current',p.key===selected?'page':'false');b.append(el('span',p.title,'paper-title'));const m=el('span',undefined,'paper-meta');m.append(el('span',p.priority+' relevance','badge '+p.priority),el('span',p.review==='kept'?'✓ In library':p.review==='summary_only'?'✓ Summary kept':p.status==='complete'?'To review':p.status));b.append(m);b.onclick=()=>route(day,p.key);row.append(b,favouriteButton(p));$('paper-list').append(row);}
  const notes=current.notes.filter(n=>(n.title+' '+n.filename).toLowerCase().includes(q));
  if(notes.length)$('paper-list').append(el('p','INDEPENDENT NOTES','note-list-heading eyebrow'));
  for(const n of notes){const row=el('div',undefined,'paper-row'),b=el('button',undefined,'paper-item'+(n.id===selectedNote?' selected':''));b.setAttribute('aria-current',n.id===selectedNote?'page':'false');b.append(el('span',n.title,'paper-title'));const m=el('span',undefined,'paper-meta');m.append(el('span','Personal note','badge'),el('span',n.saved?'✓ PDF saved':n.paper?'arXiv linked':'Link an arXiv paper'));b.append(m);b.onclick=()=>route(day,'',n.id);row.append(b,favouriteButton(n));$('paper-list').append(row);}
  if(!$('paper-list').children.length)$('paper-list').append(el('p','No matching papers or independent notes.','empty'));
  $('summary').classList.toggle('selected',!selected&&!selectedNote);
  syncStars();
}
function drawReview(){
  const box=$('review');box.replaceChildren();box.hidden=!selected&&!selectedNote;if(selectedNote){drawNoteReview(box);return;}if(!selected)return;
  const p=current.papers.find(p=>p.key===selected);if(!p)return;
  const inner=el('div',undefined,'review-box');inner.append(el('p',p.review==='kept'?'Saved to your library':p.review==='summary_only'?'Summary kept':'What would you like to keep?','review-title'));
  const buttons=el('div',undefined,'review-buttons');
  for(const [action,title,cls] of [['keep','Save PDF + keep summary','primary'],['summary','Keep summary only','outline'],['discard','Discard paper','danger']]){
    const b=el('button',title,cls);b.disabled=busy||job.status==='running'||(action==='keep'&&p.review==='kept')||(action==='summary'&&p.review!=='unreviewed');b.onclick=()=>review(p,action);buttons.append(b);
  }inner.append(buttons);
  const label=el('label',undefined,'check'),check=document.createElement('input');check.type='checkbox';check.id='sync-feedback';check.checked=feedbackChoices.get(p.key)||false;check.onchange=()=>feedbackChoices.set(p.key,check.checked);check.disabled=!p.can_feedback||busy;label.append(check,document.createTextNode('Also send interest / disinterest to Scholar Inbox'));inner.append(label);
  inner.append(el('p',!p.can_feedback?'Feedback is unavailable until this paper has a verified Scholar Inbox ID. Local review still works.':'Save or keep sends interest; discard sends disinterest. arXiv papers are matched to a verified Scholar Inbox ID first.','hint'));
  inner.append(el('p','Discard removes generated summaries, figures, reading caches and saved PDFs across all days. Your personal annotations remain.','hint'));
  if(p.feedback)inner.append(el('p',p.feedback.status==='sent'?'✓ Feedback sent to Scholar Inbox.':`Feedback ${p.feedback.status}. ${p.feedback.error||''}`,'hint'));
  box.append(inner);
}
function drawNoteReview(box){
  const note=current.notes.find(n=>n.id===selectedNote);if(!note)return;
  const inner=el('div',undefined,'review-box');inner.append(el('p',note.paper?'Linked arXiv paper':'Link a paper to your note','review-title'));
  if(note.paper){const a=el('a',note.paper.title,'linked-paper');a.href=note.paper.url;a.target='_blank';a.rel='noopener noreferrer';inner.append(a);}
  const buttons=el('div',undefined,'review-buttons note-paper-actions');
  const link=el('button',note.paper?'Change arXiv link':'Link arXiv paper',note.paper?'outline':'primary');link.disabled=busy||job.status==='running';link.onclick=()=>{$('note-arxiv-link').value=note.paper?.url||note.suggested_arxiv||'';$('note-download').checked=false;$('link-note-error').hidden=true;$('link-note-dialog').showModal();$('note-arxiv-link').focus();};buttons.append(link);
  if(note.paper){
    if(note.saved){const a=el('a','Open saved PDF','pdf-link outline');a.href=`/note-assets/${day}/${note.id}/paper.pdf`;a.target='_blank';a.rel='noopener noreferrer';buttons.append(a);}
    else{const save=el('button','Save PDF to library','primary');save.disabled=busy||job.status==='running';save.onclick=async()=>{const d=day;busy=true;drawReview();notice('Saving the linked paper’s PDF…');try{await api('/api/note/download',{day:d,id:note.id});notice('PDF saved to your library. Your note is unchanged.');}catch(e){notice(e.message,true);}finally{busy=false;await load();}};buttons.append(save);}
  }
  inner.append(buttons,el('p','Your Markdown stays untouched. Linking a paper does not start an analysis or download a PDF unless you choose to.','hint'));box.append(inner);
}
function drawFeedback(){
  $('feedback-queue').replaceChildren();
  for(const f of current?.feedback||[]){const row=el('div',undefined,'feedback-row');row.append(el('span',`${f.title}: feedback ${f.status}. ${f.error||''}`));const b=el('button','Retry feedback','outline');b.disabled=busy||job.status==='running';b.onclick=async()=>{try{b.disabled=true;const r=await api('/api/feedback/retry',{key:f.key});notice(r.status==='sent'?'Feedback sent.':r.error,r.status!=='sent');await load();}catch(e){notice(e.message,true);}finally{b.disabled=false;}};row.append(b);$('feedback-queue').append(row);}
}
async function load(){
  const version=++generation;const hash=new URLSearchParams(location.hash.slice(1));
  const [list,saved]=await Promise.all([api('/api/days'),api('/api/favourites')]);if(version!==generation)return;
  days=list.days;favourites=saved.favourites;
  const nextView=hash.get('view')==='favourites';
  const nextDay=days.includes(hash.get('day'))?hash.get('day'):days[0]||'';
  const changed=nextDay!==day||selected!==(hash.get('paper')||'')||selectedNote!==(hash.get('note')||'')||nextView!==favouritesView;day=nextDay;favouritesView=nextView;selected=hash.get('paper')||'';selectedNote=selected?'':hash.get('note')||'';displayJob(list.job);drawDays();
  $('workspace').classList.toggle('show-favourites',favouritesView);$('favourites-view').hidden=!favouritesView;
  for(const id of ['reader-top','content','feedback-queue'])$(id).hidden=favouritesView;
  $('open-favourites').setAttribute('aria-pressed',String(favouritesView));$('main').setAttribute('aria-label',favouritesView?'Favourites':'Selected reading day');syncStars();
  if(favouritesView){$('review').hidden=true;drawFavourites();if(changed)window.scrollTo({top:0,behavior:'instant'});return;}
  if(!day){current=null;selected='';selectedNote='';contentHTML=null;$('paper-list').replaceChildren();$('paper-count').textContent='0 papers · 0 notes';$('review').hidden=true;$('back').hidden=true;$('view-label').textContent='DAILY OVERVIEW';$('feedback-queue').replaceChildren();$('content').replaceChildren(el('h1','Make room for a new idea.'),el('p','Add an arXiv paper above, or collect your first Scholar Inbox digest with the daily run command.'));$('analyze').disabled=true;return;}
  const data=await api('/api/day?'+new URLSearchParams({day}));if(version!==generation)return;current=data;
  if(!data.papers.some(p=>p.key===selected))selected='';
  if(!data.notes.some(n=>n.id===selectedNote))selectedNote='';
  $('analyze').disabled=busy||job.status==='running'||!data.can_analyze;
  let html=data.summary;
  if(selected){const detail=await api('/api/paper?'+new URLSearchParams({day,key:selected}));if(version!==generation)return;html=detail.html;}
  if(selectedNote){const detail=await api('/api/note?'+new URLSearchParams({day,id:selectedNote}));if(version!==generation)return;html=detail.html;}
  // HTML is rendered and sanitized on the local server. All UI labels use textContent.
  if(contentHTML!==html){$('content').innerHTML=html;renderMath($('content'));contentHTML=html;}
  $('view-label').textContent=selected?'DETAILED READING':selectedNote?'INDEPENDENT NOTE':'DAILY OVERVIEW';$('back').hidden=!selected&&!selectedNote;
  drawList();drawReview();drawFeedback();decorateContent();if(changed)window.scrollTo({top:0,behavior:'instant'});
}
async function review(p,action){
  const sync=$('sync-feedback')?.checked||false;
  if(action==='discard'&&!confirm(`Discard “${p.title}” from every day? Generated notes, figures, caches and any saved PDF will be removed. Personal annotations are preserved.`))return;
  busy=true;drawReview();
  notice(action==='keep'?'Saving the PDF to your library…':'Saving your review…');
  try{const result=await api('/api/review',{key:p.key,action,sync_feedback:sync});notice(result.feedback?.status==='failed'?`Local review saved. ${result.feedback.error}`:action==='discard'?'Paper discarded. Local assets and generated summaries removed.':action==='keep'?'PDF saved to library. Summary kept.':'Summary kept.',result.feedback?.status==='failed');if(action==='discard')route(day);}
  catch(e){notice(e.message,true);}finally{busy=false;await load();}
}
$('close-link-note').onclick=()=>$('link-note-dialog').close();
$('link-note-form').onsubmit=async e=>{
  e.preventDefault();const d=day,id=selectedNote;busy=true;$('link-note-submit').disabled=true;$('link-note-error').hidden=true;
  try{const r=await api('/api/note/link',{day:d,id,link:$('note-arxiv-link').value,download:$('note-download').checked});$('link-note-dialog').close();notice(r.warning?`Paper linked. ${r.warning}`:r.note.saved?'Paper linked. PDF available in your library.':'Paper linked to your independent note.',!!r.warning);}
  catch(err){$('link-note-error').textContent=err.message;$('link-note-error').hidden=false;}
  finally{busy=false;$('link-note-submit').disabled=false;await load();}
};
$('summary').onclick=$('back').onclick=()=>route(day);
$('title-query').oninput=()=>{
  clearTimeout(titleSearchTimer);++titleSearchGeneration;
  if(!$('title-query').value.trim()){closeTitleSearch();return;}
  $('title-search-panel').hidden=false;$('title-search-results').replaceChildren();$('title-search-status').textContent='Searching all reading days…';
  titleSearchTimer=setTimeout(searchTitles,160);
};
$('title-query').onfocus=()=>{if($('title-query').value.trim()&&$('title-search-panel').hidden)searchTitles();};
$('title-search-form').onsubmit=e=>{e.preventDefault();const first=$('title-search-results').querySelector('a');if(first&&!$('title-search-panel').hidden)first.click();else searchTitles();};
$('title-search').onkeydown=e=>{
  if(e.key==='Escape'){e.preventDefault();$('title-query').focus();closeTitleSearch();return;}
  if(!['ArrowDown','ArrowUp'].includes(e.key))return;
  const links=[...$('title-search-results').querySelectorAll('.title-search-link')];
  if(!links.length||$('title-search-panel').hidden)return;
  e.preventDefault();const index=links.indexOf(document.activeElement),next=e.key==='ArrowDown'?(index+1)%links.length:(index<=0?links.length-1:index-1);links[next].focus();
};
document.addEventListener('click',e=>{if(!$('title-search').contains(e.target))closeTitleSearch();});
$('title-search').addEventListener('focusout',e=>{if(!$('title-search').contains(e.relatedTarget))closeTitleSearch();});
$('open-favourites').onclick=()=>{location.hash=new URLSearchParams({view:'favourites',...(day?{day}:{})}).toString();};
$('favourites-back').onclick=()=>route(day);
$('favourite-search').oninput=drawFavourites;
$('search').oninput=drawList;
$('refresh').onclick=()=>load().catch(e=>notice(e.message,true));
$('open-add').onclick=()=>{$('arxiv-day').value=day||today;$('add-error').hidden=true;$('add-dialog').showModal();$('arxiv-link').focus();};
$('close-add').onclick=()=>$('add-dialog').close();
$('add-form').onsubmit=async e=>{
  e.preventDefault();const chosen=$('arxiv-day').value,analyze=$('analyze-added').checked;$('add-submit').disabled=true;$('add-error').hidden=true;
  try{const r=await api('/api/arxiv',{day:chosen,link:$('arxiv-link').value});$('add-dialog').close();$('arxiv-link').value='';notice(r.already_added?'This paper is already in the selected day.':`Added “${r.title}” to ${chosen}.`);route(chosen);if(analyze){try{displayJob(await api('/api/analyze',{day:chosen}));}catch(err){notice(`Paper added. ${err.message} Use Analyze this day to retry.`,true);}}await load();}
  catch(err){$('add-error').textContent=err.message;$('add-error').hidden=false;}finally{$('add-submit').disabled=false;}
};
$('analyze').onclick=async()=>{try{$('analyze').disabled=true;displayJob(await api('/api/analyze',{day}));drawReview();}catch(e){notice(e.message,true);$('analyze').disabled=false;}};
window.addEventListener('hashchange',()=>load().catch(e=>notice(e.message,true)));
setInterval(()=>{if(!busy&&!pendingFavourites.size&&!$('add-dialog').open&&!$('link-note-dialog').open&&!document.hidden)load().catch(e=>notice(e.message,true));},8000);
load().catch(e=>notice(e.message,true));
