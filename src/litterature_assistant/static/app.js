'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="review-token"]').content;
const feedbackChoices = new Map();
let day = '', selected = '', selectedNote = '', days = [], current = null, generation = 0, busy = false, job = {};
let dayCounts = {};
let emptyPastDays = [], removingEmptyDays = false;
let favourites = [], favouritesView = false, contentHTML = null;
let libraries = [], libraryView = '', libraryTarget = null;
let unclassified = [], unclassifiedView = false;
let paperLinkKey = '';
const expandedLibraries = new Map();
let libraryRenderKey = '', renderedLibraryView = '';
const pendingFavourites = new Set();
let paperChatKey='', paperChatRender='', paperChatData=null, paperChatSending=false;
const openPaperChats=new Set(), paperPromptDrafts=new Map();
let titleSearchTimer, titleSearchGeneration = 0;
const today = new Intl.DateTimeFormat('en-CA', {timeZone:'Europe/Paris', year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
function el(tag, text, cls) { const n=document.createElement(tag); if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n; }
async function api(path, body) {
  const r=await fetch(path, body===undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json','X-Review-Token':token},body:JSON.stringify(body)});
  const data=await r.json(); if(!r.ok)throw new Error(data.error || 'Request failed.');return data;
}
function notice(message, error=false){$('notice').textContent=message;$('notice').className=error?'error':'';$('notice').hidden=false;}
const codexDialog = $('codex-dialog'), codexModel = $('codex-model'), codexEffort = $('codex-effort');
let codexModels = [], settingsLoad = 0;

const chosenCodexModel = () => codexModel.querySelector('input:checked')?.value || '';
function addCodexModel(id, name, description, checked) {
  const option = el('label', undefined, 'model-option'), input = document.createElement('input');
  const text = el('span');
  input.type = 'radio';
  input.name = 'codex-model';
  input.value = id;
  input.checked = checked;
  text.append(el('strong', name), el('small', description));
  option.append(input, text);
  codexModel.append(option);
}
function showCodexEfforts(selected = '') {
  const model = codexModels.find(item => item.id === chosenCodexModel());
  codexEffort.replaceChildren(new Option('Use Codex setting', ''));
  for (const effort of model?.efforts || []) codexEffort.add(new Option(effort, effort));
  codexEffort.value = model?.efforts.includes(selected) ? selected : '';
  codexEffort.disabled = !model?.efforts.length;
}
codexModel.onchange = () => showCodexEfforts();
$('close-codex-settings').onclick = () => codexDialog.close();
$('open-codex-settings').onclick = async () => {
  const request = ++settingsLoad;
  const status = $('codex-catalog-status'), error = $('codex-settings-error');
  error.hidden = true;
  status.textContent = 'Loading models…';
  codexModel.replaceChildren(codexModel.firstElementChild);
  codexEffort.replaceChildren();
  codexModel.disabled = codexEffort.disabled = $('save-codex-settings').disabled = true;
  codexDialog.showModal();
  try {
    const data = await api('/api/codex-settings');
    if (request !== settingsLoad) return;
    codexModels = data.models;
    const {model, effort} = data.selection;
    const saved = codexModels.find(item => item.id === model);
    const inherited = data.default?.model
      ? 'Currently ' + [data.default.model, data.default.effort].filter(Boolean).join(' · ') + ', from the Codex CLI configuration on this computer.'
      : 'The model configured in the Codex CLI on this computer.';
    addCodexModel('', 'Use Codex setting', inherited, !saved);
    for (const item of codexModels) addCodexModel(item.id, item.name, [item.id, item.description].filter(Boolean).join(' · '), item === saved);
    showCodexEfforts(effort);
    codexModel.querySelector('input:checked').scrollIntoView({block: 'nearest'});
    status.textContent = data.updated
      ? data.version + ' · Catalog checked ' + new Date(data.updated * 1000).toLocaleString()
      : 'Start the analysis worker on this computer to load the models its Codex CLI offers.';
    if (model && (!saved || (effort && !saved.efforts.includes(effort)))) {
      error.textContent = 'Saved choice (' + [model, effort].filter(Boolean).join(', ') + ') is unavailable. Choose and save a new setting.';
      error.hidden = false;
    }
    codexModel.disabled = !codexModels.length;
    $('save-codex-settings').disabled = false;
  } catch (err) {
    status.textContent = err.message;
  }
};
$('codex-settings-form').onsubmit = async event => {
  event.preventDefault();
  const save = $('save-codex-settings');
  save.disabled = true;
  try {
    await api('/api/codex-settings', {model: chosenCodexModel(), effort: codexEffort.value});
    codexDialog.close();
    notice('Codex settings saved for the next analysis.');
  } catch (err) {
    $('codex-settings-error').textContent = err.message;
    $('codex-settings-error').hidden = false;
  } finally {
    save.disabled = false;
  }
};
function route(d, key='', note=''){location.hash=new URLSearchParams({day:d,...(key?{paper:key}:note?{note}:{})}).toString();}
function sourceHash(source){return '#'+new URLSearchParams({day:source.day,...(source.key?{paper:source.key}:{note:source.note})});}
function libraryHash(id){return '#'+new URLSearchParams({library:id,...(day?{day}:{})});}
let preferredLibraryWidth=null,libraryDrag=null;
try{const saved=Number(localStorage.getItem('library-sidebar-width'));if(Number.isFinite(saved)&&saved>=180)preferredLibraryWidth=saved;}catch{}
function resizeLibrary(width,remember=false){
  if(width===undefined&&libraryDrag)return;
  const workspace=$('workspace'),handle=$('library-resizer');
  const available=workspace.clientWidth,reserved=window.innerWidth>1100&&!workspace.classList.contains('show-favourites')?678:328;
  const maximum=Math.max(180,Math.min(800,available-reserved));
  const fallback=window.innerWidth>1100?260:window.innerWidth>800?230:210;
  const next=Math.round(Math.max(180,Math.min(maximum,width??preferredLibraryWidth??fallback)));
  workspace.style.setProperty('--library-width',next+'px');
  handle.setAttribute('aria-valuemax',String(maximum));handle.setAttribute('aria-valuenow',String(next));handle.setAttribute('aria-valuetext',next+' pixels');
  if(remember){preferredLibraryWidth=next;try{localStorage.setItem('library-sidebar-width',String(next));}catch{}}
}
const libraryResizer=$('library-resizer');
libraryResizer.onpointerdown=e=>{
  if(e.button!==0)return;
  e.preventDefault();libraryDrag={id:e.pointerId,x:e.clientX,width:$('library-sidebar').getBoundingClientRect().width};
  libraryResizer.setPointerCapture(e.pointerId);libraryResizer.focus({preventScroll:true});document.body.classList.add('resizing-library');
};
libraryResizer.onpointermove=e=>{if(libraryDrag?.id===e.pointerId)resizeLibrary(libraryDrag.width+e.clientX-libraryDrag.x);};
function finishLibraryResize(e){
  if(libraryDrag?.id!==e.pointerId)return;
  resizeLibrary(Number(libraryResizer.getAttribute('aria-valuenow')),true);libraryDrag=null;document.body.classList.remove('resizing-library');
  if(libraryResizer.hasPointerCapture(e.pointerId))libraryResizer.releasePointerCapture(e.pointerId);
}
libraryResizer.onpointerup=libraryResizer.onpointercancel=libraryResizer.onlostpointercapture=finishLibraryResize;
libraryResizer.onkeydown=e=>{
  if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;
  e.preventDefault();const width=Number(libraryResizer.getAttribute('aria-valuenow'));
  resizeLibrary(e.key==='Home'?180:e.key==='End'?Number(libraryResizer.getAttribute('aria-valuemax')):width+(e.key==='ArrowRight'?20:-20),true);
};
libraryResizer.ondblclick=()=>{preferredLibraryWidth=null;try{localStorage.removeItem('library-sidebar-width');}catch{}resizeLibrary();};
window.addEventListener('resize',()=>resizeLibrary());
resizeLibrary();
let draggedLibraryPaper=null,libraryMoveBusy=false,moveTarget=null;
function libraryPath(library){
  const names=[],seen=new Set();
  while(library&&!seen.has(library.id)){seen.add(library.id);names.unshift(library.name);library=libraries.find(l=>l.id===library.parent_id);}
  return names.join(' / ');
}
function expandLibraryPath(id){
  const seen=new Set();
  while(id&&!seen.has(id)){seen.add(id);expandedLibraries.set(id,true);id=libraries.find(l=>l.id===id)?.parent_id;}
}
function clearLibraryDropTargets(){document.querySelectorAll('.library-drop-target').forEach(n=>n.classList.remove('library-drop-target'));}
function makePaperDraggable(node,paper,sourceId){
  node.draggable=true;node.dataset.paperId=paper.id;node.dataset.sourceLibrary=sourceId;
  node.ondragstart=e=>{
    if(libraryMoveBusy){e.preventDefault();return;}
    draggedLibraryPaper={id:paper.id,title:paper.title,source_id:sourceId};
    e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('application/x-reading-room-paper',paper.id);
    node.classList.add('library-paper-dragging');
  };
  node.ondragend=()=>{draggedLibraryPaper=null;node.classList.remove('library-paper-dragging');clearLibraryDropTargets();};
}
async function moveLibraryPaper(paper,targetId){
  if(libraryMoveBusy||paper.source_id===targetId)return false;
  libraryMoveBusy=true;++generation;
  try{
    const result=await api('/api/libraries/move',{id:paper.id,source_id:paper.source_id,target_id:targetId});
    ++generation;libraries=result.libraries;expandLibraryPath(targetId);libraryRenderKey='';drawLibraries();
    notice(`Moved “${paper.title}” to ${libraryPath(libraries.find(l=>l.id===targetId))}.`);
    await load();return true;
  }finally{libraryMoveBusy=false;}
}
function openPaperMove(paper,sourceId){
  moveTarget={id:paper.id,title:paper.title,source_id:sourceId};
  $('move-paper-title').textContent=paper.title;$('move-library-error').hidden=true;
  const select=$('move-library-target');select.replaceChildren();
  for(const library of libraries.filter(l=>l.id!==sourceId).sort((a,b)=>libraryPath(a).localeCompare(libraryPath(b)))){
    const option=el('option',libraryPath(library));option.value=library.id;select.append(option);
  }
  $('move-library-submit').disabled=!select.options.length;$('move-library-dialog').showModal();
}
$('close-move-library').onclick=()=>$('move-library-dialog').close();
$('move-library-form').onsubmit=async e=>{
  e.preventDefault();$('move-library-submit').disabled=true;$('move-library-error').hidden=true;
  try{if(await moveLibraryPaper(moveTarget,$('move-library-target').value))$('move-library-dialog').close();}
  catch(error){$('move-library-error').textContent=error.message;$('move-library-error').hidden=false;}
  finally{$('move-library-submit').disabled=false;}
};
function drawLibraries(){
  if(draggedLibraryPaper)return;
  if(libraryView&&libraryView!==renderedLibraryView)expandLibraryPath(libraryView);
  renderedLibraryView=libraryView;
  const renderKey=JSON.stringify([libraries,libraryView,favouritesView,day,selected,selectedNote]);
  if(renderKey===libraryRenderKey)return;
  libraryRenderKey=renderKey;
  const list=$('library-list');list.replaceChildren();
  function drawLibrary(library){
    const group=el('div',undefined,'library-group'),toggle=el('button',undefined,'library-toggle');
    const panel=el('div',undefined,'library-papers');panel.id='library-papers-'+library.id;
    toggle.type='button';toggle.dataset.libraryId=library.id;toggle.title=libraryPath(library)+' — Drop a paper here to move it';toggle.setAttribute('aria-controls',panel.id);
    toggle.setAttribute('aria-expanded',String(!!expandedLibraries.get(library.id)));
    toggle.classList.toggle('selected',library.id===libraryView);
    const chevron=el('span','›','library-chevron');chevron.setAttribute('aria-hidden','true');
    toggle.append(chevron,el('span',library.name,'library-name'),el('span',String(library.papers.length),'library-count'));
    panel.hidden=!expandedLibraries.get(library.id);
    toggle.onclick=()=>{const open=panel.hidden;expandedLibraries.set(library.id,open);panel.hidden=!open;toggle.setAttribute('aria-expanded',String(open));};
    group.ondragover=e=>{
      if(!draggedLibraryPaper||libraryMoveBusy)return;
      e.stopPropagation();if(draggedLibraryPaper.source_id===library.id)return;
      e.preventDefault();e.dataTransfer.dropEffect='move';clearLibraryDropTargets();toggle.classList.add('library-drop-target');
    };
    group.ondragleave=e=>{if(!group.contains(e.relatedTarget))toggle.classList.remove('library-drop-target');};
    group.ondrop=e=>{
      if(!draggedLibraryPaper)return;
      e.preventDefault();e.stopPropagation();const paper=draggedLibraryPaper;draggedLibraryPaper=null;clearLibraryDropTargets();
      moveLibraryPaper(paper,library.id).catch(error=>notice(error.message,true));
    };
    const actions=el('div',undefined,'library-actions');
    const overview=el('a','View library','library-overview');overview.href=libraryHash(library.id);
    overview.setAttribute('aria-label','View library: '+libraryPath(library));overview.setAttribute('aria-current',library.id===libraryView?'page':'false');
    const add=el('button','+ Sublibrary','quiet');add.type='button';add.setAttribute('aria-label','New sublibrary in '+libraryPath(library));add.onclick=()=>openNewLibrary(library.id);
    actions.append(overview,add);panel.append(actions);
    for(const child of libraries.filter(l=>l.parent_id===library.id))panel.append(drawLibrary(child));
    for(const paper of library.papers){
      const row=el('div',undefined,'library-paper-row'),source=paper.sources[0],link=el(source?'a':'span',paper.title,'library-paper');
      link.title=paper.title;
      if(source){link.href=sourceHash(source);link.setAttribute('aria-current',paper.sources.some(s=>s.day===day&&(s.key? s.key===selected:s.note===selectedNote))&&!libraryView&&!favouritesView?'page':'false');}
      else link.title=paper.title+' — The original reading entry is no longer available.';
      makePaperDraggable(link,paper,library.id);
      const move=el('button','↗','library-move');move.type='button';move.title='Move paper';move.setAttribute('aria-label','Move '+paper.title);move.onclick=()=>openPaperMove(paper,library.id);
      row.append(link,move);panel.append(row);
    }
    if(!library.papers.length)panel.append(el('p','No papers here. Drop a paper onto this library.','hint'));
    group.append(toggle,panel);return group;
  }
  for(const library of libraries.filter(l=>!l.parent_id))list.append(drawLibrary(library));
  if(!libraries.length)list.append(el('p','Group papers by topic with a new library.','hint'));
}
function drawPaperLibraries(){
  const box=$('paper-libraries');box.replaceChildren();
  const item=selected?current?.papers.find(p=>p.key===selected):current?.notes.find(n=>n.id===selectedNote);
  box.hidden=!item;if(!item)return;
  const button=el('button','Add to library','outline');button.onclick=()=>openLibraryPicker(item);box.append(button);
  for(const library of libraries.filter(l=>l.papers.some(p=>p.id===item.favourite_id))){
    const link=el('a',libraryPath(library),'library-chip');link.href=libraryHash(library.id);box.append(link);
  }
}
function drawLibraryChoices(checked){
  const choices=$('library-choices');choices.replaceChildren();
  for(const library of libraries){
    const label=el('label',undefined,'check'),input=el('input');input.type='checkbox';input.value=library.id;
    input.checked=checked?checked.has(library.id):library.papers.some(p=>p.id===libraryTarget.favourite_id);
    label.append(input,document.createTextNode(libraryPath(library)));choices.append(label);
  }
  if(!libraries.length)choices.append(el('p','Create your first library to add this paper.'));
}
function openLibraryPicker(item){
  libraryTarget={favourite_id:item.favourite_id,title:item.title};$('library-paper-title').textContent=item.title;
  $('library-error').hidden=true;drawLibraryChoices();$('library-dialog').showModal();
}
function openNewLibrary(parentId=''){
  const select=$('library-parent');select.replaceChildren(el('option','Top-level library'));select.options[0].value='';
  for(const library of libraries){const option=el('option',libraryPath(library));option.value=library.id;select.append(option);}
  select.value=parentId;
  $('library-name').value='';$('new-library-error').hidden=true;$('new-library-dialog').showModal();$('library-name').focus();
}
$('new-library').onclick=$('new-library-from-paper').onclick=()=>openNewLibrary();
$('close-new-library').onclick=()=>$('new-library-dialog').close();
$('close-library').onclick=()=>$('library-dialog').close();
$('new-library-form').onsubmit=async e=>{
  e.preventDefault();$('create-library').disabled=true;$('new-library-error').hidden=true;
  try{
    const result=await api('/api/library',{name:$('library-name').value,parent_id:$('library-parent').value||null});++generation;libraries=result.libraries;
    $('new-library-dialog').close();expandLibraryPath(result.id);libraryRenderKey='';drawLibraries();notice('Library created. Obsidian index updated.');
    if($('library-dialog').open){const checked=new Set([...$('library-choices').querySelectorAll('input:checked')].map(i=>i.value));checked.add(result.id);drawLibraryChoices(checked);}
    else{location.hash=libraryHash(result.id);await load();}
  }catch(error){$('new-library-error').textContent=error.message;$('new-library-error').hidden=false;}
  finally{$('create-library').disabled=false;}
};
$('library-form').onsubmit=async e=>{
  e.preventDefault();$('save-libraries').disabled=true;$('library-error').hidden=true;
  const chosen=[...$('library-choices').querySelectorAll('input:checked')].map(input=>input.value);
  try{
    const result=await api('/api/libraries/set',{id:libraryTarget.favourite_id,libraries:chosen});++generation;libraries=result.libraries;
    $('library-dialog').close();notice('Libraries saved. Obsidian index updated.');await load();
  }catch(error){$('library-error').textContent=error.message;$('library-error').hidden=false;}
  finally{$('save-libraries').disabled=false;}
};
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
  try{const result=await api('/api/favourite',{id,favourite});++generation;favourites=result.favourites;notice(favourite?'Added to favourites.':'Removed from favourites.');if(favouritesView||libraryView||unclassifiedView)drawFavourites();}
  catch(e){notice(e.message,true);}
  finally{pendingFavourites.delete(id);syncStars();if(!pendingFavourites.size)await load().catch(e=>notice(e.message,true));}
}
function drawFavourites(){
  const library=libraries.find(l=>l.id===libraryView),items=unclassifiedView?unclassified:libraryView?(library?.papers||[]):favourites;
  $('collection-title').textContent=unclassifiedView?'Unclassified':libraryView?(library?libraryPath(library):'Library unavailable'):'Favourites';
  $('collection-intro').textContent=unclassifiedView?`${items.length} ${items.length===1?'paper':'papers'} across your digests, not assigned to any library.`:libraryView?`${items.length} ${items.length===1?'paper':'papers'} · Saved in Libraries.md in your Obsidian vault.`:'Papers and personal notes you want to return to, across all your reading days.';
  $('favourite-search').placeholder=unclassifiedView?'Find an unclassified paper…':libraryView?'Find a paper in this library…':'Find a favourite…';
  $('favourite-search').setAttribute('aria-label',unclassifiedView?'Find an unclassified paper':libraryView?'Find a paper in this library':'Find a favourite');
  $('favourites-view').setAttribute('aria-label',unclassifiedView?'Unclassified digest papers':libraryView?'Library papers':'Favourite papers and personal notes');
  const list=$('favourite-list'),q=$('favourite-search').value.toLowerCase().trim();list.replaceChildren();
  const matches=items.filter(f=>[f.title,...f.sources.map(s=>s.title+' '+s.day)].join(' ').toLowerCase().includes(q));
  if(!matches.length){const empty=el('div',undefined,'favourites-empty');empty.append(el('span','☆','empty-star'),el('h2',items.length?'No matching papers':unclassifiedView?'No unclassified papers':libraryView?'This library is ready for papers':'Your favourites start here'),el('p',items.length?'Try another title, note or reading date.':unclassifiedView?'New digest papers appear here until you add them to a library.':libraryView?'Open a paper summary and choose Add to library to organize it here.':'Click a yellow star beside any daily paper or personal note to keep it here.'));list.append(empty);}
  for(const f of matches){
    const card=el('article',undefined,'favourite-card'),body=el('div',undefined,'favourite-body'),heading=el('h2');
    if(f.sources.length){const a=el('a',f.title);a.href=sourceHash(f.sources[0]);heading.append(a);}else heading.textContent=f.title;
    body.append(el('span',f.id.startsWith('note:')?'PERSONAL NOTE':'PAPER','eyebrow'),heading);
    const sources=el('div',undefined,'favourite-sources');
    for(const source of f.sources){const a=el('a',`${source.note?'Personal note':'Daily reading'} · ${source.day}`);a.href=sourceHash(source);if(source.note)a.title=source.title;sources.append(a);}
    if(!f.sources.length)sources.append(el('span','The original reading entry is no longer available.'));
    if(f.url){try{const url=new URL(f.url);if(url.protocol==='https:'&&!url.username&&!url.password){const a=el('a','Open paper ↗');a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';sources.append(a);}}catch{}}
    body.append(sources);const actions=el('div',undefined,'collection-actions');actions.append(favouriteButton({favourite_id:f.id,title:f.title}));if(libraryView||unclassifiedView){const edit=el('button',unclassifiedView?'Add to library':'Edit libraries','quiet');edit.onclick=()=>openLibraryPicker({favourite_id:f.id,title:f.title});actions.append(edit);}card.append(body,actions);if(libraryView)makePaperDraggable(card,f,libraryView);list.append(card);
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
function displayJob(j){job=j;$('job').hidden=j.status==='idle';$('job').textContent=j.status==='running' ? j.key?(j.mode==='add'?'Preparing a short discussion takeaway…':j.mode==='discuss'?'Codex is answering your question… The digest and scores are unchanged.':'Codex is reading the selected paper… The current digest remains available until the new analysis succeeds.'):(j.message||`Reading papers for ${j.day} on this computer…`) : j.message||'';$('analyze').disabled=busy||j.status==='running'||!day;}
function drawDays(){
  const hadTabFocus=document.activeElement?.getAttribute('role')==='tab';
  const cleanup=$('remove-empty-days');
  cleanup.disabled=removingEmptyDays||busy||!emptyPastDays.length;
  cleanup.textContent=removingEmptyDays?'Removing…':emptyPastDays.length?'Remove empty past days':'No empty past days';
  cleanup.title=emptyPastDays.length?`Remove ${emptyPastDays.length} past ${emptyPastDays.length===1?'day':'days'} with no papers or personal notes from the bar. Vault files are kept.`:'No empty past days to remove.';
  $('date-count').textContent=`${days.length} reading days`;$('days').replaceChildren();
  for(const d of days){const dt=new Date(d+'T12:00:00'),b=el('button',undefined,'day');b.role='tab';b.setAttribute('aria-selected',String(d===day&&!favouritesView&&!libraryView));b.tabIndex=d===day?0:-1;b.append(el('small',dt.toLocaleDateString('en-GB',{weekday:'short',year:'numeric'})),el('span',dt.toLocaleDateString('en-GB',{day:'numeric',month:'short'})));const counts=dayCounts[d];if(counts){const meta=el('span',undefined,'day-counts');meta.title='Unread: not added to a library and no PDF saved locally';meta.append(el('span',`${counts.papers} ${counts.papers===1?'paper':'papers'}`),el('span',`${counts.unread} unread`));b.append(meta);}b.onclick=()=>route(d);b.onkeydown=e=>{if(['ArrowLeft','ArrowRight','Home','End'].includes(e.key)){e.preventDefault();let i=days.indexOf(d);i=e.key==='Home'?0:e.key==='End'?days.length-1:(i+(e.key==='ArrowRight'?1:-1)+days.length)%days.length;route(days[i]);}};$('days').append(b);if(hadTabFocus&&d===day)b.focus({preventScroll:true});}
}
function drawList(){
  $('paper-list').replaceChildren();if(!current)return;
  $('paper-count').textContent=`${current.papers.length} papers · ${current.notes.length} notes`;
  const q=$('search').value.toLowerCase();
  for(const p of current.papers.filter(p=>[p.title,...(p.keywords||[])].join(' ').toLowerCase().includes(q))){
    const row=el('div',undefined,'paper-row'),b=el('button',undefined,'paper-item'+(p.key===selected?' selected':''));
    b.setAttribute('aria-current',p.key===selected?'page':'false');b.append(el('span',p.title,'paper-title'));
    if(p.keywords?.length)b.append(el('span',p.keywords.join(' · '),'paper-keywords'));
    const m=el('span',undefined,'paper-meta');
    const relevance=el('span',`Relevance ${p.priority==null?'pending':p.priority+'/5'}${p.legacy_rating?' (legacy)':p.provisional?' (provisional)':''}`,'badge score-'+p.priority);
    relevance.title='Thesis fit: research topic and experimental conditions. Legacy ratings await reassessment.';
    const exploration=el('span',`Exploration ${p.exploration==null?'pending':p.exploration+'/5'}`,'badge exploration');
    exploration.title='Related research directions supported by strong experiments or major scientific novelty.';
    m.append(relevance,exploration,el('span',p.review==='kept'?'✓ In library':p.review==='summary_only'?'✓ Summary kept':p.status==='complete'?'To review':p.status));
    b.append(m);b.onclick=()=>route(day,p.key);row.append(b,favouriteButton(p));$('paper-list').append(row);
  }
  const notes=current.notes.filter(n=>(n.title+' '+n.filename).toLowerCase().includes(q));
  if(notes.length)$('paper-list').append(el('p','INDEPENDENT NOTES','note-list-heading eyebrow'));
  for(const n of notes){const row=el('div',undefined,'paper-row'),b=el('button',undefined,'paper-item'+(n.id===selectedNote?' selected':''));b.setAttribute('aria-current',n.id===selectedNote?'page':'false');b.append(el('span',n.title,'paper-title'));const m=el('span',undefined,'paper-meta');m.append(el('span','Personal note','badge'),el('span',n.saved?'✓ PDF saved':n.paper?'arXiv linked':'Link an arXiv paper'));b.append(m);b.onclick=()=>route(day,'',n.id);row.append(b,favouriteButton(n));$('paper-list').append(row);}
  if(!$('paper-list').children.length)$('paper-list').append(el('p','No matching papers or independent notes.','empty'));
  $('summary').classList.toggle('selected',!selected&&!selectedNote);
  syncStars();
}
function savedPdfLink(href,request){
  const a=el('a','Open saved PDF','pdf-link outline');a.href=href;a.target='_blank';a.rel='noopener noreferrer';a.title='Open the saved file in your default PDF app';
  let opening=false;
  a.onclick=async e=>{
    if(e.metaKey||e.ctrlKey||e.shiftKey||e.altKey)return;
    e.preventDefault();if(opening)return;opening=true;a.setAttribute('aria-busy','true');
    notice('Opening the saved PDF in your default PDF app…');
    try{await api('/api/pdf/open',request);notice('PDF opened in your default app. Save your highlights there to keep them with this library copy.');}
    catch(error){notice(error.message,true);}
    finally{opening=false;a.removeAttribute('aria-busy');}
  };
  return a;
}
function drawReview(){
  const box=$('review');box.replaceChildren();box.hidden=!selected&&!selectedNote;if(selectedNote){drawNoteReview(box);return;}if(!selected)return;
  const p=current.papers.find(p=>p.key===selected);if(!p)return;
  const inner=el('div',undefined,'review-box');inner.append(el('p',p.saved?'Saved to your library':p.review==='summary_only'?'Summary kept':'What would you like to keep?','review-title'));
  if(p.arxiv_url){const a=el('a',p.title,'linked-paper');a.href=p.arxiv_url;a.target='_blank';a.rel='noopener noreferrer';inner.append(a);}
  const sourceButtons=el('div',undefined,'review-buttons note-paper-actions');
  const link=el('button',p.arxiv_url?'Change arXiv link':'Link arXiv paper','outline');link.disabled=busy||job.status==='running';link.onclick=()=>{paperLinkKey=p.key;$('paper-arxiv-link').value=p.arxiv_url||'';$('link-paper-error').hidden=true;$('link-paper-dialog').showModal();$('paper-arxiv-link').focus();};sourceButtons.append(link);
  if(p.saved)sourceButtons.append(savedPdfLink(`/assets/${p.key}/paper.pdf`,{key:p.key}));
  inner.append(sourceButtons);
  const buttons=el('div',undefined,'review-buttons note-paper-actions');
  for(const [action,title,cls] of [['keep','Save PDF + keep summary','primary'],['summary','Keep summary only','outline'],['discard','Discard paper','danger']]){
    if(p.saved&&action!=='discard')continue;
    const b=el('button',title,cls);b.disabled=busy||(job.status==='running'&&action!=='discard')||(action==='summary'&&p.review!=='unreviewed');b.onclick=()=>review(p,action);buttons.append(b);
  }if(!p.saved)inner.append(buttons);
  const label=el('label',undefined,'check'),check=document.createElement('input');check.type='checkbox';check.id='sync-feedback';check.checked=feedbackChoices.get(p.key)||false;check.onchange=()=>feedbackChoices.set(p.key,check.checked);check.disabled=!p.can_feedback||busy;label.append(check,document.createTextNode('Also send interest / disinterest to Scholar Inbox'));inner.append(label);
  inner.append(el('p',!p.can_feedback?'Feedback is unavailable until this paper has a verified Scholar Inbox ID. Local review still works.':'Save or keep sends interest; discard sends disinterest. arXiv papers are matched to a verified Scholar Inbox ID first.','hint'));
  inner.append(el('p','Discard removes generated summaries, figures, reading caches and saved PDFs across all days. Your personal annotations remain.','hint'));
  if(p.feedback)inner.append(el('p',p.feedback.status==='sent'?'✓ Feedback sent to Scholar Inbox.':`Feedback ${p.feedback.status}. ${p.feedback.error||''}`,'hint'));
  if(p.saved)inner.append(buttons);
  box.append(inner);
}
function drawNoteReview(box){
  const note=current.notes.find(n=>n.id===selectedNote);if(!note)return;
  const inner=el('div',undefined,'review-box');inner.append(el('p',note.saved?'Saved to your library':note.paper?'Linked arXiv paper':'Link a paper to your note','review-title'));
  if(note.paper){const a=el('a',note.paper.title,'linked-paper');a.href=note.paper.url;a.target='_blank';a.rel='noopener noreferrer';inner.append(a);}
  const buttons=el('div',undefined,'review-buttons note-paper-actions');
  const link=el('button',note.paper?'Change arXiv link':'Link arXiv paper',note.paper?'outline':'primary');link.disabled=busy||job.status==='running';link.onclick=()=>{$('note-arxiv-link').value=note.paper?.url||note.suggested_arxiv||'';$('note-download').checked=false;$('link-note-error').hidden=true;$('link-note-dialog').showModal();$('note-arxiv-link').focus();};buttons.append(link);
  if(note.paper){
    if(note.saved)buttons.append(savedPdfLink(`/note-assets/${day}/${note.id}/paper.pdf`,{day,note:note.id}));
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
  const [list,saved,collections]=await Promise.all([api('/api/days'),api('/api/favourites'),api('/api/libraries')]);if(version!==generation)return;
  days=list.days;dayCounts=list.counts||{};emptyPastDays=list.empty_past_days||[];favourites=saved.favourites;libraries=collections.libraries;unclassified=collections.unclassified||[];
  const nextView=hash.get('view')==='favourites',nextUnclassified=hash.get('view')==='unclassified',nextLibrary=nextView||nextUnclassified?'':hash.get('library')||'';
  const nextDay=days.includes(hash.get('day'))?hash.get('day'):days[0]||'';
  const changed=nextDay!==day||selected!==(hash.get('paper')||'')||selectedNote!==(hash.get('note')||'')||nextView!==favouritesView||nextLibrary!==libraryView||nextUnclassified!==unclassifiedView;day=nextDay;libraryView=nextLibrary;favouritesView=nextView;unclassifiedView=nextUnclassified;selected=hash.get('paper')||'';selectedNote=selected?'':hash.get('note')||'';displayJob(list.job);drawDays();
  const collectionView=favouritesView||!!libraryView||unclassifiedView;
  if(changed||collectionView||!selected)$('paper-progress').hidden=true;
  $('unclassified-count').textContent=unclassified.length;$('open-unclassified').setAttribute('aria-pressed',String(unclassifiedView));$('open-unclassified').classList.toggle('selected',unclassifiedView);
  $('workspace').classList.toggle('show-favourites',collectionView);resizeLibrary();$('favourites-view').hidden=!collectionView;$('daily-sidebar').hidden=collectionView;drawLibraries();
  for(const id of ['reader-top','content','feedback-queue','paper-libraries'])$(id).hidden=collectionView;
  $('paper-workspace').hidden=collectionView||!selected;
  setPaperChatLayout(!collectionView&&!!selected&&openPaperChats.has(selected));
  $('open-favourites').setAttribute('aria-pressed',String(favouritesView));$('main').setAttribute('aria-label',collectionView?'Paper collection':'Selected reading day');syncStars();
  if(collectionView){$('review').hidden=true;drawFavourites();if(changed)window.scrollTo({top:0,behavior:'instant'});return;}
  if(!day){$('paper-libraries').hidden=true;current=null;selected='';selectedNote='';contentHTML=null;$('paper-list').replaceChildren();$('paper-count').textContent='0 papers · 0 notes';$('review').hidden=true;$('back').hidden=true;$('view-label').textContent='DAILY OVERVIEW';$('feedback-queue').replaceChildren();$('content').replaceChildren(el('h1','Make room for a new idea.'),el('p','Add an arXiv paper above, or collect your first Scholar Inbox digest with the daily run command.'));$('analyze').disabled=true;return;}
  const data=await api('/api/day?'+new URLSearchParams({day}));if(version!==generation)return;current=data;
  if(!data.papers.some(p=>p.key===selected))selected='';
  $('paper-workspace').hidden=!selected;
  if(!selected)setPaperChatLayout(false);
  if(!data.notes.some(n=>n.id===selectedNote))selectedNote='';
  $('analyze').disabled=busy||job.status==='running'||!data.can_analyze;
  let html=data.summary;
  if(selected){const detail=await api('/api/paper?'+new URLSearchParams({day,key:selected}));if(version!==generation)return;html=detail.html;drawPaperWorkspace(detail.chat);drawPaperProgress(detail.progress);}
  else $('paper-progress').hidden=true;
  if(selectedNote){const detail=await api('/api/note?'+new URLSearchParams({day,id:selectedNote}));if(version!==generation)return;html=detail.html;}
  // HTML is rendered and sanitized on the local server. All UI labels use textContent.
  if(contentHTML!==html){$('content').innerHTML=html;renderMath($('content'));contentHTML=html;}
  $('view-label').textContent=selected?'DETAILED READING':selectedNote?'INDEPENDENT NOTE':'DAILY OVERVIEW';$('back').hidden=!selected&&!selectedNote;
  drawList();drawReview();drawPaperLibraries();drawFeedback();decorateContent();if(changed)window.scrollTo({top:0,behavior:'instant'});
}
function drawPaperProgress(progress){
  const box=$('paper-progress'),bar=$('paper-progress-bar');
  box.hidden=!progress||!['queued','running','incomplete'].includes(progress.status);
  if(box.hidden)return;
  const labels={queued:'Awaiting analysis',loading:'Loading paper',preparing:'Preparing pages',reading:'Reading pages',assessing:'Assessing evidence',writing:'Writing analysis',saving:'Saving analysis'};
  const stopped=progress.status==='incomplete';
  $('paper-progress-label').textContent=stopped?'Analysis interrupted — retry to continue':labels[progress.stage]||'Analyzing paper';
  box.classList.toggle('interrupted',stopped);
  const total=Number(progress.total)||0,done=Math.min(total,Math.max(0,Number(progress.completed)||0));
  if(total){bar.max=total;bar.value=done;}
  else if(stopped||progress.status==='queued'){bar.max=1;bar.value=0;}
  else bar.removeAttribute('value');
  $('paper-progress-count').textContent=total?`${done} / ${total} steps`:'';
  const pages=progress.pages_total?`${progress.pages_read||0} / ${progress.pages_total} pages read · `:'';
  const remaining=total?`${total-done} ${total-done===1?'step':'steps'} remaining. `:'';
  $('paper-progress-detail').textContent=stopped?(progress.message||'The previous result is preserved. Retry analysis to continue.'):
    progress.status==='queued'?'Waiting to start.':`${pages}${remaining}Page batches, assessment, writing, saving — not a time estimate.`;
}
function draftKey(key){return `paper-analysis-draft:${key}`;}
function setPaperChatLayout(open){
  $('main').classList.toggle('paper-chat-open',open);
  $('reader-body').classList.toggle('with-chat',open);
  $('paper-chat').hidden=!open;
  $('open-paper-chat').setAttribute('aria-expanded',String(open));
}
function savePaperDraft(){
  if(!paperChatKey)return;
  paperPromptDrafts.set(paperChatKey,$('paper-prompt').value);
  try{localStorage.setItem(draftKey(paperChatKey),$('paper-prompt').value);}catch{}
}
function drawPaperWorkspace(chat){
  $('paper-workspace').hidden=false;
  if(paperChatKey!==selected){
    savePaperDraft();paperChatKey=selected;paperChatRender='';
    let draft=paperPromptDrafts.get(selected)||'';
    try{draft=localStorage.getItem(draftKey(selected))||draft;}catch{}
    $('paper-prompt').value=draft;$('obsidian-fallback').hidden=true;
  }
  paperChatData=chat;
  const open=openPaperChats.has(selected);
  setPaperChatLayout(open);
  $('open-obsidian').disabled=busy||job.status==='running';
  $('send-paper-prompt').disabled=busy||paperChatSending||job.status==='running';
  const action=chat.analysis_action||'analyze';
  $('restart-paper-analysis').textContent={analyze:'Analyze paper',retry:'Retry analysis',restart:'Restart analysis'}[action];
  $('restart-paper-analysis').disabled=busy||paperChatSending||job.status==='running';
  $('restart-paper-analysis').title='Read this paper from scratch, rewrite the generated digest, and reassess relevance, exploration, and evidence quality. Your personal notes and saved discussion additions are preserved.';
  const analysis=chat.analysis||{};
  $('paper-analysis-status').textContent=analysis.error||(['queued','running'].includes(analysis.status)?'Codex is rebuilding the digest and reassessing its scores. The previous result stays visible until the replacement succeeds.':analysis.status==='complete'?'Digest and scores updated.':$('restart-paper-analysis').title);
  const renderKey=JSON.stringify([day,selected,chat.messages,chat.mode,chat.status,chat.addition]);
  if(renderKey!==paperChatRender){
    const log=$('paper-chat-messages');log.replaceChildren();
    for(const m of chat.messages){
      const entry=el('div',undefined,`paper-chat-message ${m.role}`);
      entry.append(el('span',m.role==='user'?'YOU':'CODEX','eyebrow'));
      const body=el('div',undefined,'markdown');body.innerHTML=m.html;renderMath(body);entry.append(body);
      if(m.role==='assistant'){
        const adding=chat.mode==='add'&&chat.addition?.message_id===m.id&&chat.addition?.day===day&&['queued','running'].includes(chat.status);
        const add=el('button',m.added?'Added to this note':adding?'Summarizing…':'Add to analysis','outline add-analysis');
        add.title='Save a short paragraph combining your question’s context with this reply’s conclusion.';
        add.dataset.added=String(m.added);const d=day,key=selected;
        add.onclick=async()=>{
          busy=true;drawPaperWorkspace(paperChatData);
          try{const result=await api('/api/paper/add-to-analysis',{day:d,key,message_id:m.id});if(!result.added)displayJob(result);notice(result.added?'This exchange is already saved in the note.':'Preparing a short paragraph from your question and this reply…');}
          catch(e){notice(e.message,true);}finally{busy=false;await load();}
        };
        entry.append(add);
      }
      log.append(entry);
    }
    paperChatRender=renderKey;log.scrollTop=log.scrollHeight;
  }
  for(const button of $('paper-chat-messages').querySelectorAll('.add-analysis'))button.disabled=button.dataset.added==='true'||busy||job.status==='running';
  $('paper-chat-status').textContent=chat.mode==='add'?(chat.error||(['queued','running'].includes(chat.status)?'Condensing the question and answer into a short paragraph…':chat.status==='complete'?'Discussion takeaway saved. The original conversation is unchanged.':'The discussion takeaway is ready to retry.')):chat.mode==='discuss'?(chat.error||(['queued','running'].includes(chat.status)?'Codex is answering your question. You can leave and return to the saved conversation.':'Conversation saved. The digest and scores are unchanged.')):'Prompts and replies are saved with this paper.';
}
$('paper-prompt').oninput=savePaperDraft;
$('open-paper-chat').onclick=()=>{openPaperChats.add(selected);drawPaperWorkspace(paperChatData);$('paper-prompt').focus();};
$('close-paper-chat').onclick=()=>{openPaperChats.delete(selected);drawPaperWorkspace(paperChatData);};
$('restart-paper-analysis').onclick=async()=>{
  const d=day,key=selected;busy=true;drawPaperWorkspace(paperChatData);
  try{displayJob(await api('/api/paper/analyze',{day:d,key}));notice('Paper analysis started. Codex will rebuild the digest and reassess its scores.');}
  catch(e){notice(e.message,true);}finally{busy=false;await load();}
};
$('open-obsidian').onclick=async()=>{
  const d=day,key=selected;busy=true;$('open-obsidian').disabled=true;
  try{
    const result=await api('/api/paper/obsidian',{day:d,key});
    if(day===d&&selected===key){const link=$('obsidian-fallback');link.href=result.url;link.hidden=false;}
    notice('Your “My analysis” section is ready at the top of the paper note. Opening Obsidian…');
    window.location.href=result.url;
  }catch(e){notice(e.message,true);}finally{busy=false;await load();}
};
$('paper-chat-form').onsubmit=async e=>{
  e.preventDefault();if(paperChatSending)return;
  const d=day,key=selected,prompt=$('paper-prompt').value;
  paperChatSending=true;$('send-paper-prompt').disabled=true;
  try{
    const result=await api('/api/paper/discuss',{day:d,key,prompt});displayJob(result);
    paperPromptDrafts.delete(key);try{localStorage.removeItem(draftKey(key));}catch{}
    if(paperChatKey===key&&$('paper-prompt').value===prompt)$('paper-prompt').value='';
    notice('Your message has been saved. Codex is preparing a reply; the digest and scores are unchanged.');
  }catch(error){notice(error.message,true);}finally{paperChatSending=false;await load();}
};
async function review(p,action){
  const sync=$('sync-feedback')?.checked||false;
  if(action==='discard'&&!confirm(`Discard “${p.title}” from every day? Generated notes, figures, caches and any saved PDF will be removed. Personal annotations are preserved.`))return;
  busy=true;drawReview();
  notice(action==='discard'?'Stopping any active analysis before discarding…':action==='keep'?'Saving the PDF to your library…':'Saving your review…');
  try{const result=await api('/api/review',{key:p.key,action,sync_feedback:sync});notice(result.feedback?.status==='failed'?`Local review saved. ${result.feedback.error}`:action==='discard'?'Paper discarded. Local assets and generated summaries removed.':action==='keep'?'PDF saved to library. Summary kept.':'Summary kept.',result.feedback?.status==='failed');if(action==='discard')route(day);}
  catch(e){notice(e.message,true);}finally{busy=false;await load();}
}
$('close-link-paper').onclick=()=>$('link-paper-dialog').close();
$('link-paper-form').onsubmit=async e=>{
  e.preventDefault();const key=paperLinkKey;busy=true;$('link-paper-submit').disabled=true;$('link-paper-error').hidden=true;
  try{await api('/api/paper/link',{key,link:$('paper-arxiv-link').value});$('link-paper-dialog').close();notice('arXiv link updated. Existing summaries and saved PDFs are unchanged.');}
  catch(err){$('link-paper-error').textContent=err.message;$('link-paper-error').hidden=false;}
  finally{busy=false;$('link-paper-submit').disabled=false;await load();}
};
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
$('open-unclassified').onclick=()=>{location.hash=new URLSearchParams({view:'unclassified',...(day?{day}:{})}).toString();};
$('favourites-back').onclick=()=>route(day);
$('favourite-search').oninput=drawFavourites;
$('search').oninput=drawList;
$('refresh').onclick=()=>load().catch(e=>notice(e.message,true));
$('remove-empty-days').onclick=async()=>{
  if(removingEmptyDays||busy||!emptyPastDays.length)return;
  removingEmptyDays=true;++generation;drawDays();
  try{
    const result=await api('/api/days/remove-empty',{});
    if(result.removed.includes(day)&&!favouritesView&&!libraryView&&!unclassifiedView){
      const next=days.find(d=>!result.removed.includes(d))||'';
      history.replaceState(null,'','#'+new URLSearchParams({day:next}));
    }
    notice(result.removed.length?`Removed ${result.removed.length} empty past ${result.removed.length===1?'day':'days'} from the bar.`:'No empty past days to remove.');
  }catch(e){notice(e.message,true);}
  finally{removingEmptyDays=false;await load().catch(e=>notice(e.message,true));}
};
$('open-add').onclick=()=>{$('arxiv-day').value=day||today;$('add-error').hidden=true;$('add-dialog').showModal();$('arxiv-link').focus();};
$('close-add').onclick=()=>$('add-dialog').close();
$('add-form').onsubmit=async e=>{
  e.preventDefault();const chosen=$('arxiv-day').value,analyze=$('analyze-added').checked;$('add-submit').disabled=true;$('add-error').hidden=true;
  try{const r=await api('/api/arxiv',{day:chosen,link:$('arxiv-link').value});$('add-dialog').close();$('arxiv-link').value='';notice(r.restored?`Restored “${r.title}” to ${chosen}.`:r.already_added?'This paper is already in the selected day.':`Added “${r.title}” to ${chosen}.`);route(chosen);if(analyze){try{displayJob(await api('/api/analyze',{day:chosen}));}catch(err){notice(`Paper added. ${err.message} Use Analyze this day to retry.`,true);}}await load();}
  catch(err){$('add-error').textContent=err.message;$('add-error').hidden=false;}finally{$('add-submit').disabled=false;}
};
$('analyze').onclick=async()=>{try{$('analyze').disabled=true;displayJob(await api('/api/analyze',{day}));drawReview();}catch(e){notice(e.message,true);$('analyze').disabled=false;}};
window.addEventListener('hashchange',()=>load().catch(e=>notice(e.message,true)));
setInterval(()=>{if(!busy&&!draggedLibraryPaper&&!libraryMoveBusy&&!pendingFavourites.size&&!$('add-dialog').open&&!$('link-note-dialog').open&&!$('link-paper-dialog').open&&!$('library-dialog').open&&!$('new-library-dialog').open&&!$('move-library-dialog').open&&!document.hidden)load().catch(e=>notice(e.message,true));},8000);
load().catch(e=>notice(e.message,true));
