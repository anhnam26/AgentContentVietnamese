// Extra browser views use only the JSON embedded in the standalone document.
const ex=data.tables;
function resetView(){
 topbar.replaceChildren();main.replaceChildren();
}
function compareView(k='original'){
 resetView();
 dropdown('Nhóm đề',Object.entries(groups),k,compareView,true);
 const g=ex.support[k],a=ex.ai[k],names={W:'W · Nháp',D:'D · Chỉ loại',V:'V · Kiểm tra và viết lại'},q=ex.policy[k];
 const ratio=(x,n)=>x+' / '+n+'  ('+num(100*x/n,1)+'%)';
 add(main,'h2','Tất cả lượt thử · '+groups[k]);
 const arms=q?['W','D','V']:['W','V'];
 const out=box(main,'pane');
 grid(out,['Nhánh','Đầu ra','Câu có nguồn','Rà soát AI · F','Llama · F','Dấu hiệu lời đọc','Giây / lượt','Token / lượt'],
 arms.map(z=>{const x=g.all[z],sec=g.costs[z+'_s'],tok=g.costs[z+'_tokens'];return [names[z],x.out+'/'+g.attempts,x.lines,z==='D'?q.D_F:a.all[z].counts.F,x.F,x.hits.spoken,
 z==='D'?'—':num(sec?.mean,2),z==='D'?'—':num(tok?.mean)]}));
 p(out,'D dùng kết quả vòng đầu và cùng ngưỡng thời lượng. D không có thời gian chạy độc lập. Không gán 0 token cho yêu cầu thiếu log.','small');
 if(q){
  grid(out,['Thời gian đợi mô hình','Số lần gọi','Giây TB','Token TB','Lượt đủ token'],arms.map(z=>[names[z],q.cost[z+'_calls'].sum,num(q.cost[z+'_seconds'].mean,2),num(q.cost[z+'_tokens'].mean),q.cost[z+'_tokens'].n]));
  p(out,q.static_fallbacks+' kịch bản V lấy từ vòng chỉ chạy Static, tương ứng '+q.unchecked+'/'+q.cited+' câu có nguồn.','callout');
 }else p(out,'Nhật ký 2026-12-08 thiếu token của giám khảo trong vòng Verify.','callout');
 add(main,'h2','Chỉ xét '+g.pairs+' cặp có đủ W và V','split');
 const pane=box(main,'pane');
 grid(pane,['Nhánh','Qua kiểm tra lại','Llama F','Rà soát AI F','Thời lượng ước tính'],['W','V'].map(z=>{
  const x=g.both[z];return [names[z],ratio(x.combined.pass,x.lines),ratio(x.F,x.lines),ratio(a.both[z].counts.F,x.lines),num(x.duration.mean,2)+' s'];}));
 const e=g.edits;
 p(pane,e.identical+' câu trùng hoàn toàn · '+e.revised+' câu sửa · '+e.removed+' câu bị bỏ · '+e.added+' câu thêm.','info');
 add(pane,'h3','Giữ thông tin theo các mức điều kiện');
 const labels={spoken:'Từ khóa cùng câu',cited:'Kèm đúng mã đoạn',audit:'Đúng mã và AI cho F',llama:'Đúng mã và Llama cho F',both:'Đúng mã và cùng cho F'};
 grid(pane,['Điều kiện','Có trong W','Có trong V','Giữ từ W','Mất','Thêm'],Object.entries(labels).map(([key,label])=>{
  const x=ex.retained[k][key].paired;
  return [label,x.W+'/'+x.available,x.V+'/'+x.available,ratio(x.retained,x.W),x.lost,x.added];}));
 p(pane,'Mỗi bài có bốn dấu hiệu chọn trước khi tính bảng. Cùng một dòng phải thỏa các điều kiện. Tỷ lệ giữ lấy mẫu số là số có ở W. Nhãn là kết quả máy, chưa có phiếu thủ công.','small');
}
function corpusView(by='source',field='tokens',source='all'){
 resetView();
 const setting=[['source','Nguồn báo'],['category','Chuyên mục']];
 dropdown('Nhóm theo',setting,by,x=>corpusView(x,field));
 dropdown('Thước đo',[['tokens','Token'],['documents','Tài liệu']],field,x=>corpusView(by,x,source));
 if(by==='category')dropdown('Lọc nguồn',[['all','Tất cả nguồn'],...ex.source.map(x=>[x.source,x.source])],source,x=>corpusView(by,field,x));
 const rows=(source==='all'?ex[by]:ex.cross.filter(x=>x.source===source)).slice().sort((a,b)=>+b[field]-a[field]);
 const sum=key=>rows.reduce((n,r)=>n+Number(r[key]),0),total=sum(field);
 const key=field==='tokens'?'tokens':'docs';
 meter(main,[[by==='source'?'Nguồn':'Nhãn',rows.length],['Tổng',num(total)],['Train',num(sum('train_'+key))],['Validation',num(sum('validation_'+key))]]);
 const pane=box(main,'pane');add(pane,'h2',field==='tokens'?'Phân bố token có cả EOS':'Số bài sau làm sạch');
 const label=source==='all'?'toàn bộ corpus':source;
 p(pane,'Tỷ trọng trên '+label+'. Chiều dài mỗi thanh theo tỷ lệ so với nhóm lớn nhất.','small');
 for(const row of rows.slice(0,12)){
  const r=box(pane,'rank');add(r,'span',row[by]);const bg=box(r,'rail'),bar=box(bg);
  bar.style.width=100*row[field]/rows[0][field]+'%';add(r,'span',num(100*row[field]/total,2)+'%');
 }
 const table=box(main,'pane split');add(table,'h2','Đủ '+rows.length+' nhóm · '+label);
 grid(table,[by==='source'?'Nguồn':'Chuyên mục','Tài liệu','Token','Bài train','Token train','Bài val.','Token val.'],
 rows.map(x=>[x[by],...['documents','tokens','train_docs','train_tokens','validation_docs','validation_tokens'].map(k=>num(x[k]))]));
 p(table,'Tổng được cộng từ từng cặp nguồn và chuyên mục. Không tính token đệm. Nhãn chuyên mục phụ thuộc cách phân loại của từng báo.','small');
}
function trainingView(start=2000){
 resetView();
 const tr=ex.loss.train,full=ex.loss.validation_full,quick=ex.loss.validation_quick,end=tr.at(-1)[0];
 dropdown('Hiển thị',[['2000','Phóng to từ bước 2.000'],['1','Toàn bộ quá trình']],String(start),x=>trainingView(+x),true);
 meter(main,[['Số tham số',num(ex.training.parameters)],['Bước train',num(tr.length)],['Validation nhanh / đủ',quick.length+' / '+full.length],['Loss toàn tập cuối',num(full.at(-1)[1],5)]]);
 const pane=box(main,'pane');
 add(pane,'h2','Loss theo bước tối ưu · nat / token đích');
 const leg=box(pane,'legend');
 for(const [label,c] of [['Train','#6196bc'],['Trung bình 100 bước','#15597d'],['Validation nhanh','#ad521d'],['Validation toàn tập','#00716e']])
 add(leg,'span',label).style.setProperty('--c',c);
 const canvas=add(pane,'canvas',null,'plot');canvas.setAttribute('aria-label','Loss theo từng bước, có bảng validation bên dưới');
 const line=add(pane,'input',null,'slider');
 line.type='range';line.min=start;line.max=end;line.value=end;line.setAttribute('aria-label','Chọn bước train');
 const tip=p(pane,'','info');
 let s=0;
 const series=tr.map(([i,y,l],j)=>{s+=y;if(j>=100)s-=tr[j-100][1];return [i,s/Math.min(100,j+1),l]});
 const draw=()=>{
  const w=canvas.clientWidth,h=canvas.clientHeight;
  if(!w)return;
  const f=window.devicePixelRatio||1;canvas.width=w*f;canvas.height=h*f;
  const ctx=canvas.getContext('2d');ctx.scale(f,f);
  const x=n=>53+(w-80)*(n-start)/(end-start),ymin=start===1?2:2.15,ymax=start===1?11:3.05;
  const y=v=>h-34-(h-57)*(v-ymin)/(ymax-ymin);
  ctx.font='13px Segoe UI, sans-serif';
  ctx.textAlign='right';ctx.fillStyle='#304e5b';ctx.strokeStyle='#dbe5e8';
  for(let i=0;i<=5;i++){
   const v=ymin+i*(ymax-ymin)/5;
   ctx.beginPath();ctx.moveTo(51,y(v));ctx.lineTo(w-25,y(v));ctx.stroke();
   ctx.fillText(num(v,2),45,y(v)+4);
  }
  ctx.textAlign='center';
  const nt=w>580?6:3;
  for(let i=0;i<=nt;i++){const k=Math.round(start+i*(end-start)/nt);ctx.fillText(num(k),x(k),h-9)}
  ctx.fillStyle='#397db13b';
  for(const [i,l] of tr)if(i>=start)ctx.fillRect(x(i),y(l),1.5,1.5);
  ctx.strokeStyle='#15597d';ctx.beginPath();for(const [i,l] of series)if(i>=start)ctx.lineTo(x(i),y(l));ctx.stroke();
  for(const [values,c,r] of [[quick,'#ad521d',2.9],[full,'#00716e',4.6]])for(const [i,l] of values){
   if(i<start)continue;ctx.fillStyle=c;ctx.beginPath();ctx.arc(x(i),y(l),r,0,2*Math.PI);ctx.fill();
  }
  const k=+line.value,obs=tr[k-1];
  ctx.strokeStyle='#192f45';ctx.beginPath();ctx.moveTo(x(k),8);ctx.lineTo(x(k),h-30);ctx.stroke();
  ctx.fillStyle='#192f45';ctx.beginPath();ctx.arc(x(k),y(obs[1]),3.5,0,2*Math.PI);ctx.fill();
  let text='Bước '+num(k)+' · Train '+num(obs[1],6)+' · Dòng '+num(obs[2])+' của metrics.jsonl';
  for(const [values,t] of [[quick,'nhanh'],[full,'toàn tập']]){
   const v=values.find(x=>x[0]===k);
   if(v)text+=' · Validation '+t+' '+num(v[1],6)+' (dòng '+num(v[2])+')';
  }tip.textContent=text;
 };
 const ro=new ResizeObserver(()=>{if(canvas.isConnected)draw();else ro.disconnect()});ro.observe(canvas);
 line.oninput=draw;
 canvas.onpointerdown=e=>{line.value=Math.round(start+(end-start)*(e.offsetX-53)/(canvas.clientWidth-80));draw()};
 p(pane,'Chọn điểm trên đồ thị hoặc kéo thanh để đọc bước huấn luyện. Validation chỉ hiện ở đúng bước có log. Mỗi giá trị train là quan sát trên một lô.','small');
 const actions=box(pane,'actions');for(const [i] of full){
  const btn=add(actions,'button',num(i));btn.onclick=()=>{line.value=i;draw()};
 }
 add(pane,'h3','Tám lần đo validation toàn tập','split');
 grid(pane,['Bước','Loss','Perplexity','Số chuỗi','Token đích'],ex.training.log.full.map(q=>[num(q.global_step),num(q.loss,6),num(q.perplexity,4),num(q.sequences),num(q.tokens)]));
 p(pane,'Tính lại từ trọng số đã xuất trên '+num(ex.measure.tokens)+' token đích cho loss '+num(ex.measure.loss,8)+'. Chênh lệch tuyệt đối so với log là '+num(ex.measure.absolute_delta)+'.','info');
 p(pane,'SHA-256 · metrics.jsonl · '+ex.training.log.log_sha256,'small');
 draw();
}
function notesView(key='B02',kind='swap'){
 resetView();
 dropdown('Điều kiện',[['swap','Gán nhầm số có thật'],['novel','Số không có trong nguồn'],['value','Đối chứng đúng']],kind,x=>notesView(key,x));
 arrows(dropdown('Bài báo',Object.entries(data.slots).map(([k,r])=>[k,k+' · '+r.title]),key,x=>notesView(x,kind),true));
 const item=data.slots[key],names={reference:'Ghi chú câu chuẩn',passage:'Ghi chú nguyên đoạn',copied_error:'Ghi chú lặp lỗi'},low=item.trials.find(t=>t.kind===kind);
 add(main,'h2',item.title);add(main,'blockquote',item.excerpt.text,'evidence');
 p(main,'Câu đích đầu vào · '+low.before,'info');
 const selected=data.notes.rows.filter(r=>r.case===key&&r.kind===kind);
 const layout=box(main,selected.length===2?'twocol':'layout');
 for(const mode of Object.keys(names)){
  const row=selected.find(r=>r.note===mode);
  if(!row)continue;
  const pane=box(layout,'pane');add(pane,'h2',names[mode]);p(pane,row.claim);
  add(pane,'h3','Lời đọc sau Verify/Rewrite','split');
  const z={exact_reference:'Khớp nguyên câu và mã',unchanged_error:'Còn nguyên câu sai',other:'Đổi cách viết hoặc đã bỏ',blocked:'Chặn kịch bản',both:'Còn cả hai bản'};
  pane.append(tag(z[row.outcome],row.outcome==='exact_reference'?'good':'bad'));
  if(row.only_normalized_good==='True'&&row.outcome!=='exact_reference')pane.append(tag('Khớp theo quy tắc mở rộng','good'));
  const match=row.after.filter(s=>s.sources.includes(item.excerpt.id)||s.text===low.before);
  if(!match.length)p(pane,row.error||'Không còn câu dẫn mã ban đầu.','small');else for(const r of match)p(pane,r.text);
  const det=add(pane,'details');add(det,'summary','Xem mọi câu có nguồn');for(const r of row.after)p(det,r.sources.join(' · ')+' · '+r.text);
  p(pane,num(row.seconds,2)+' giây · '+num(row.tokens)+' token','small');
 }
 const foot=box(main,'pane split');add(foot,'h2','Toàn bộ 24 bài cùng điều kiện');
 grid(foot,['Dạng ghi chú','Khớp nguyên','Khớp mở rộng','Còn nguyên lỗi','Chặn','Giây TB'],Object.keys(names).flatMap(k=>{
  const r=data.notes.summary[k+'_'+kind];if(!r)return [];
  return [[names[k],r.exact.exact_reference||0,r.only_normalized_good,r.exact.unchanged_error||0,r.exact.blocked||0,num(r.seconds.mean,2)]];
 }));
 p(foot,'Khớp mở rộng tính cả nguyên đoạn nguồn hoặc câu chuẩn sau chuẩn hóa, có đúng mã và không còn câu sai theo phép khớp. Điều kiện đầu vào đúng không có nhánh ghi chú lặp lỗi.','small');
}
captions.push('Kết quả W/D/V','Corpus','Loss 110M');
renderers.push(compareView,corpusView,trainingView);
if(data.notes){captions.push('Đổi ghi chú');renderers.push(notesView)}
