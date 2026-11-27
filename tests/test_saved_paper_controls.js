// Run with: node --test tests/test_saved_paper_controls.js
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(new URL('../src/litterature_assistant/static/app.js', `file://${__filename}`), 'utf8');
class Element {
  constructor(tag, text, cls) { this.tag=tag; this.textContent=text; this.className=cls; this.children=[]; }
  append(...children) { this.children.push(...children); }
  replaceChildren() { this.children=[]; }
  showModal() { this.open=true; }
  focus() {}
  setAttribute(name,value) {this[name]=value;}
  removeAttribute(name) {delete this[name];}
}
function render(paper, running=false) {
  const elements=new Map();
  const context={
    $:id=>{if(!elements.has(id))elements.set(id,new Element('div'));return elements.get(id);},
    el:(...args)=>new Element(...args),
    document:{createElement:tag=>new Element(tag),createTextNode:text=>new Element('text',text)},
    current:{papers:[paper]}, selected:paper.key, selectedNote:'', busy:false,
    job:{status:running?'running':'idle'}, feedbackChoices:new Map(), paperLinkKey:'',
    review:()=>{}, api:async()=>({opened:true}), notice:()=>{},
  };
  vm.createContext(context);
  vm.runInContext(source.slice(source.indexOf('function savedPdfLink('),source.indexOf('function drawNoteReview(')),context);
  context.drawReview();
  const all=[];
  function visit(node) {all.push(node);node.children.forEach(visit);}
  visit(elements.get('review'));
  return {all,context,elements};
}
const paper={key:'a'.repeat(20),title:'A saved paper',arxiv_url:'https://arxiv.org/abs/2504.08385',review:'kept',saved:true};

for(const review of ['kept','unreviewed','summary_only'])test(`local PDF gets usable saved controls (${review})`,()=>{
  const {all,context,elements}=render({...paper,review});
  assert.ok(all.some(n=>n.textContent==='Saved to your library'));
  assert.ok(all.some(n=>n.tag==='a'&&n.href===paper.arxiv_url));
  const pdf=all.find(n=>n.textContent==='Open saved PDF');
  assert.equal(pdf.tag,'a');
  assert.equal(pdf.href,`/assets/${paper.key}/paper.pdf`);
  assert.ok(!all.some(n=>n.textContent==='Save PDF + keep summary'));
  const change=all.find(n=>n.textContent==='Change arXiv link');
  assert.equal(change.disabled,false);
  change.onclick();
  assert.equal(context.paperLinkKey,paper.key);
  assert.equal(elements.get('paper-arxiv-link').value,paper.arxiv_url);
  assert.equal(elements.get('link-paper-dialog').open,true);
});
test('missing saved PDF can be downloaded again',()=>{
  const {all}=render({...paper,saved:false});
  assert.ok(!all.some(n=>n.textContent==='Open saved PDF'));
  assert.equal(all.find(n=>n.textContent==='Save PDF + keep summary').disabled,false);
});
test('saved PDF remains openable during analysis',()=>{
  const {all}=render(paper,true);
  assert.equal(all.find(n=>n.textContent==='Open saved PDF').tag,'a');
  assert.equal(all.find(n=>n.textContent==='Change arXiv link').disabled,true);
});
test('ordinary PDF click uses the native opener and leaves the browser on the paper',async()=>{
  const {all,context}=render(paper);
  const calls=[];let prevented=false;
  context.api=async(path,body)=>calls.push([path,body.key]);
  await all.find(n=>n.textContent==='Open saved PDF').onclick({preventDefault:()=>{prevented=true;}});
  assert.equal(prevented,true);
  assert.deepEqual(calls,[['/api/pdf/open',paper.key]]);
});
test('opener failure is shown without silently opening a browser copy',async()=>{
  const {all,context}=render(paper);const notices=[];
  context.api=async()=>{throw new Error('Helper unavailable');};
  context.notice=(...args)=>notices.push(args);
  const pdf=all.find(n=>n.textContent==='Open saved PDF');
  await pdf.onclick({preventDefault:()=>{}});
  assert.deepEqual(notices.at(-1),['Helper unavailable',true]);
  assert.equal(pdf['aria-busy'],undefined);
});
