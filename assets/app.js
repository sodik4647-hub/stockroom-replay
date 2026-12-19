(() => {
  'use strict';
  const $=id=>document.getElementById(id);
  const S={state:null,busy:'',editor:null,snapshot:null,replay:null,replayVersion:0,stockPage:0,journalPage:0,
    import:null,importController:null,importVersion:0,fileVersion:0,downloading:new Set(),
    trace:null,traceController:null,traceVersion:0,count:null,countController:null,countVersion:0,countSequence:0,
    countOptions:new WeakMap(),period:null,periodController:null,periodVersion:0,periodPage:0};
  const K={receipt:'Приход',sale:'Расход',customer_return:'Возврат покупателя',correction:'Корректировка'};
  const NUM=new Intl.NumberFormat('ru-RU');
  const PAGE=25,JOURNAL_PAGE=25,TRACE_PAGE=25,PERIOD_PAGE=25,MAX_CSV=1_048_576,MAX_COUNT_ROWS=50,MAX_COUNTED=500_000_000;
  const PERIOD_METRICS=[['opening','На начало'],['received','Приход'],['sold','Расход'],['returned','Возврат'],
    ['correctionIn','Коррекция +'],['correctionOut','Коррекция −'],['closing','На конец'],['movementCount','Операций']];
  const fold=value=>String(value??'').normalize('NFC').trim().toLocaleLowerCase('ru');
  const normal=value=>String(value??'').normalize('NFC').trim();
  const points=value=>Array.from(value).length;
  const integer=(value,min,max)=>{
    const text=String(value??'').trim().replace(/^−/,'-');
    if(!/^[-+]?\d{1,10}$/.test(text))return null;
    const result=Number(text);
    return Number.isInteger(result)&&result>=min&&result<=max?result:null;
  };
  const dateOK=date=>/^\d{4}-\d{2}-\d{2}$/.test(date)&&!date.startsWith('0000-')&&
    Number.isFinite(Date.parse(date))&&new Date(`${date}T12:00:00Z`).toISOString().slice(0,10)===date;
  const isoToday=()=>{
    const now=new Date();
    return `${now.getFullYear().toString().padStart(4,'0')}-${String(now.getMonth()+1).padStart(2,'0')}-${String(now.getDate()).padStart(2,'0')}`;
  };
  const number=value=>Number.isSafeInteger(value)?NUM.format(value):'—';
  const make=(tag,cls='',value)=>{
    const item=document.createElement(tag);if(cls)item.className=cls;
    if(value!==undefined)item.textContent=String(value);return item;
  };
  const button=(cls,label)=>{const item=make('button',cls,label);item.type='button';return item;};
  const text=(element,value='',state='')=>{
    if(typeof element==='string')element=$(element);
    if(!element)return;
    if(element.textContent!==value)element.textContent=value;
    if(element.dataset.state!==state)element.dataset.state=state;
  };
  const show=(id,visible)=>{const target=$(id);if(target)target.hidden=!visible;};
  const enabled=(id,ready)=>{const target=$(id);if(target)target.disabled=!ready;};
  const value=id=>$(id)?.value??'';
  const addListener=(id,...args)=>$(id)?.addEventListener(...args);
  const focus=(item,fallback)=>{
    const target=item?.isConnected&&!item.disabled&&!item.hidden?item:$(fallback);
    target?.focus();
  };
  const setBusy=kind=>{S.busy=kind;controls();};
  const unsetBusy=()=>{S.busy='';controls();};

  class HttpError extends Error{
    constructor(status,data){
      super(data?.message||data?.error||`Локальный сервер ответил ${status}.`);
      this.status=status;this.code=data?.code||data?.error;this.data=data;
    }
  }
  function errorMessage(error){
    return error instanceof HttpError?error.message:'Не удалось получить ответ локального сервера. Проверьте, что он запущен.';
  }
  async function fetchLocal(path,method='GET',body,signal,accept='application/json'){
    const headers={Accept:accept};
    if(body!==undefined)headers['Content-Type']='application/json';
    const response=await fetch(path,{method,signal,headers,cache:'no-store',credentials:'same-origin',redirect:'error',
      ...(body===undefined?{}:{body:JSON.stringify(body)})});
    if(!response.ok){throw new HttpError(response.status,await response.json().catch(()=>null));}
    return response;
  }
  async function json(path,method='GET',body,signal){
    const response=await fetchLocal(path,method,body,signal);
    if(!/^application\/json(?:;|$)/i.test(response.headers.get('Content-Type')||''))throw new Error('Expected JSON');
    return response.json();
  }
  function normalizeState(raw){
    const state=raw?.state||raw;
    if(!Number.isInteger(state?.revision)||!Array.isArray(state.products)||!Array.isArray(state.movements)
      ||!Array.isArray(state.snapshot?.rows))throw new Error('Invalid state');
    return state;
  }
  function chooseProducts(){
    if(!S.state)return;
    for(const id of ['event-sku','trace-sku','period-sku']){
      const target=$(id);if(!target)continue;
      const selection=target.value;
      target.replaceChildren(new Option(id==='period-sku'?'Все позиции':'Выберите SKU',''),...S.state.products.map(product=>
        new Option(`${product.sku} · ${product.name}`,product.sku)));
      target.value=S.state.products.some(product=>product.sku===selection)?selection:'';
      if(id==='event-sku'&&!target.value&&S.state.products.length===1)target.value=S.state.products[0].sku;
    }
  }
  function stockRow(record){
    const row=make('tr','stock-row');row.dataset.sku=record.sku;row.setAttribute('role','row');
    const caption=make('td','stock-info');caption.setAttribute('role','rowheader');
    caption.append(make('strong','stock-name',record.name),make('small','stock-sku',record.sku));
    const balance=make('td','stock-quantity',number(record.onHand));
    const threshold=make('td','stock-threshold',number(record.reorderAt));
    const advisory=make('td','stock-reorder');
    const flag=make('span','stock-status',record.reorder?`+${number(record.advisoryQuantity)} к порогу`:'Не нужно');
    flag.dataset.state=record.reorder?'reorder':'ok';advisory.append(flag);
    const actions=make('td','stock-actions');
    const edit=button('button button-quiet stock-edit','Изменить');edit.dataset.sku=record.sku;
    edit.setAttribute('aria-label',`Изменить ${record.sku}`);actions.append(edit);
    for(const cell of [balance,threshold,advisory,actions])cell.setAttribute('role','cell');
    row.append(caption,balance,threshold,advisory,actions);return row;
  }
  function renderStock(){
    const current=S.snapshot||S.state?.snapshot;
    if(!current)return;
    const rows=current.rows,query=fold(value('stock-search')),filter=value('stock-filter');
    const matching=rows.filter(row=>(!query||fold(`${row.sku} ${row.name}`).includes(query))&&
      (filter!=='reorder'||row.reorder)&&(filter!=='zero'||row.onHand===0));
    const pages=Math.max(1,Math.ceil(matching.length/PAGE));
    S.stockPage=Math.min(S.stockPage,pages-1);
    $('stock-list')?.replaceChildren(...matching.slice(S.stockPage*PAGE,(S.stockPage+1)*PAGE).map(stockRow));
    text('stock-count',`Показано ${matching.length} из ${rows.length}`);
    text('stock-page',`Страница ${S.stockPage+1} из ${pages}`);
    show('stock-empty',!matching.length);
    if(!matching.length)text('stock-empty',rows.length?'Нет позиций под этим фильтром. Попробуйте очистить поиск.':'Нет позиций. Добавьте первый SKU.');
    show('stock-pagination',pages>1);
    show('stock-prev',pages>1);show('stock-next',pages>1);show('stock-page',pages>1);
    enabled('stock-prev',S.stockPage>0);enabled('stock-next',S.stockPage+1<pages);
    text('replay-snapshot-title',S.snapshot?`Остатки на ${current.date} включительно`:'Остатки по всем записям');
    text('stock-caption',S.snapshot?`Движения до ${current.date} включительно; каталог и пороги берутся из текущих настроек.`:
      'Все записанные движения, включая даты позже сегодняшней.');
    text('count-skus',number(rows.length));
    text('count-units',number(rows.reduce((total,row)=>total+row.onHand,0)));
    text('count-reorder',number(rows.filter(row=>row.reorder).length));
  }
  function ledgerRow(movement){
    const row=make('li','ledger-row');row.dataset.movementId=movement.id;row.dataset.kind=movement.kind;
    const info=make('div','ledger-info');
    const header=make('div','ledger-header');
    const title=make('strong','ledger-title',movement.sku);
    const kind=make('span','ledger-kind',K[movement.kind]||movement.kind);kind.dataset.kind=movement.kind;
    const time=make('time','ledger-date',movement.date);time.dateTime=movement.date;
    const meta=make('div','ledger-meta');meta.append(time,make('span','ledger-reference',`Источник: ${movement.reference}`),
      make('span','ledger-sequence',`№ ${number(movement.sequence)}`));
    header.append(title,kind);info.append(header,meta);
    if(movement.note)info.append(make('p','ledger-note',movement.note));
    const delta=movement.kind==='sale'?-movement.quantity:movement.quantity;
    const units=make('strong','ledger-quantity',`${delta>0?'+':''}${number(delta)}`);
    row.append(info,units);return row;
  }
  function renderJournal(){
    if(!S.state)return;
    const all=[...S.state.movements].sort((a,b)=>a.date.localeCompare(b.date)||a.sequence-b.sequence);
    const sku=value('journal-sku'),kind=value('journal-kind');
    const list=all.filter(move=>(!sku||move.sku===sku)&&(!kind||move.kind===kind));
    const pages=Math.max(1,Math.ceil(list.length/JOURNAL_PAGE));
    S.journalPage=Math.min(S.journalPage,pages-1);
    $('journal-list')?.replaceChildren(...list.slice(S.journalPage*JOURNAL_PAGE,(S.journalPage+1)*JOURNAL_PAGE).map(ledgerRow));
    text('count-events',number(all.length));
    text('journal-count',`Записей: ${number(list.length)}`);
    text('journal-page',`Страница ${S.journalPage+1} из ${pages}`);
    show('journal-empty',!list.length);
    show('journal-pagination',pages>1);
    show('journal-prev',pages>1);show('journal-next',pages>1);show('journal-page',pages>1);
    enabled('journal-prev',S.journalPage>0);enabled('journal-next',S.journalPage+1<pages);
  }
  function invalidateReplay(notice=''){
    S.replayVersion++;S.replay?.abort();S.replay=null;
    if(notice)text('replay-feedback',notice,'error');
  }
  function invalidateImport(notice=''){
    S.importVersion++;S.importController?.abort();S.importController=null;S.import=null;
    show('import-result',false);
    if(notice)text('import-feedback',notice,'error');
  }
  function applyState(raw,allowRollback=false){
    const next=normalizeState(raw);
    if(S.state&&next.revision<S.state.revision&&!allowRollback)return false;
    const changed=S.state?.revision!==next.revision;
    S.state=next;
    if(changed){
      if(S.replay||S.snapshot){
        invalidateReplay('Журнал изменился. Сейчас показаны все записи; рассчитайте выбранную дату заново.');
        S.snapshot=null;S.stockPage=0;
      }
      if((S.import||S.importController)&&S.busy!=='import')invalidateImport('Журнал изменился. Проверьте CSV снова.');
      if(S.trace||S.traceController)invalidateTrace('Журнал изменился. Покажите историю выбранного SKU заново.','error');
      if((S.count||S.countController)&&S.busy!=='count')invalidateCount('Журнал изменился. Введённые числа сохранены; проверьте пересчёт снова.','error');
      if(S.period||S.periodController)invalidatePeriod('Журнал изменился. Даты и SKU сохранены; рассчитайте период заново.','error');
    }
    chooseProducts();setCountChoices();renderStock();renderJournal();controls();return true;
  }
  async function readState(allowRollback=false){
    const before=S.state?.revision;
    const response=await json('/api/state');
    return applyState(response,allowRollback&&S.state?.revision===before);
  }
  function controls(){
    const loaded=Boolean(S.state),busy=Boolean(S.busy);
    enabled('reload-state',!busy);enabled('sku-open',loaded&&!busy);
    enabled('event-open',loaded&&!busy&&S.state.products.length>0);
    const skuSaving=S.busy==='sku',eventSaving=S.busy==='event';
    enabled('sku-save',loaded&&S.editor?.type==='sku'&&!busy);
    enabled('sku-close',!skuSaving);enabled('sku-code',!skuSaving&&S.editor?.type==='sku'&&!S.editor.sku);
    enabled('sku-name',!skuSaving);enabled('sku-threshold',!skuSaving);
    enabled('event-save',loaded&&S.editor?.type==='event'&&!busy);
    enabled('event-close',!eventSaving);
    for(const id of ['event-sku','event-kind','event-date','event-quantity','event-source','event-note'])enabled(id,!eventSaving);
    enabled('replay-preview',loaded&&!busy&&!S.replay&&dateOK(value('replay-date')));
    enabled('replay-current',loaded&&!busy&&Boolean(S.snapshot||value('replay-date')||S.replay));
    const draftDate=value('replay-date'),matchesDate=S.snapshot?S.snapshot.date===draftDate:!draftDate;
    const exports=[['snapshot-export','display',loaded&&matchesDate&&!S.replay],['export-current','all',loaded],['backup-download','backup',loaded]];
    for(const [id,key,ready] of exports){
      const target=$(id);
      if(target){const available=ready&&!busy&&!S.downloading.has(key);target.setAttribute('aria-disabled',String(!available));
        if(target.tagName==='BUTTON')target.disabled=!available;}
    }
    const input=value('import-csv');
    enabled('import-preview',loaded&&!busy&&!S.importController&&Boolean(input.trim()));
    enabled('import-commit',loaded&&!busy&&Boolean(S.import&&S.import.csv===input&&S.import.revision===S.state.revision&&S.import.preview.added>0));
    enabled('import-clear',S.busy!=='import'&&Boolean(input||value('import-file')||S.import||S.importController));
    for(const id of ['import-csv','import-file','import-sample'])enabled(id,S.busy!=='import');
    const tracing=Boolean(S.traceController),trace=S.trace;
    enabled('trace-sku',loaded&&S.state.products.length>0);
    const traceReady=loaded&&!busy&&!tracing&&Boolean(traceSelection());
    enabled('trace-preview',traceReady);
    enabled('trace-clear',Boolean(trace||tracing||value('trace-sku')||value('trace-date')));
    enabled('trace-prev',traceReady&&Boolean(trace?.offset));
    enabled('trace-next',traceReady&&Boolean(trace&&trace.offset+TRACE_PAGE<trace.total));
    $('trace-result')?.setAttribute('aria-busy',String(tracing));
    countControls();periodControls();
  }
  async function reload(){
    if(S.busy)return;
    setBusy('load');text('status-bar','Читаем локальный журнал…','busy');
    try{await readState(true);text('status-bar',`Локальный журнал открыт. Ревизия ${S.state.revision}.`,'success');}
    catch(error){text('status-bar',errorMessage(error),'error');}
    finally{unsetBusy();}
  }
  function openEditor(type,trigger,sku=''){
    const dialog=$(`${type}-dialog`);
    if(!S.state||S.busy||S.editor||!dialog||dialog.open)return;
    if(type==='event'&&!S.state.products.length)return;
    const recorded=sku&&S.state.products.find(product=>product.sku===sku);
    if(sku&&!recorded)return;
    S.editor={type,trigger,sku,revision:S.state.revision};
    $(`${type}-form`)?.reset();
    if(type==='sku'){
      text('sku-heading',recorded?'Изменить позицию':'Добавить позицию');
      $('sku-code').value=recorded?.sku||'';
      $('sku-name').value=recorded?.name||'';
      $('sku-threshold').value=String(recorded?.reorderAt??0);
    }else{
      chooseProducts();$('event-date').value=isoToday();showDateValue('event-date');updateMovementHelp();
    }
    text(`${type}-feedback`);controls();dialog.showModal();
    focus($(type==='sku'?(recorded?'sku-name':'sku-code'):'event-sku'),`${type}-close`);
  }
  function leaveEditor(type,saved=false){
    const editor=S.editor,dialog=$(`${type}-dialog`);
    if(!editor||editor.type!==type)return;
    S.editor=null;
    if(dialog?.open)dialog.close();
    if(S.busy===type)unsetBusy();else controls();
    const replacement=editor.sku&&Array.from($('stock-list')?.querySelectorAll('button[data-sku]')||[]).find(candidate=>candidate.dataset.sku===editor.sku);
    focus(replacement||editor.trigger,saved?(type==='sku'?'sku-open':'event-open'):`${type}-open`);
  }
  function showDateValue(id){
    const date=value(id);
    text(`${id}-note`,dateOK(date)?`Выбрано: ${date}`:'');
  }
  function updateMovementHelp(){
    const kind=value('event-kind'),correction=kind==='correction';
    const help=correction?'Укажите целое со знаком: например −3 или +2. Причина обязательна.':
      kind==='sale'?'Укажите положительное целое количество. Расход уменьшит остаток автоматически.':
      'Укажите положительное целое количество: от 1 до 100 000.';
    text('event-quantity-help',help);
    if($('event-quantity'))$('event-quantity').inputMode=correction?'text':'numeric';
    const note=$('event-note');if(note)note.required=correction;
  }
  function productDraft(editor){
    const rawSku=value('sku-code').trim(),name=normal(value('sku-name')),
      reorderAt=integer(value('sku-threshold'),0,1000000);
    if(!/^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$/.test(rawSku))throw new Error('SKU: от 1 до 32 знаков. Латиница, цифры, точка, дефис или подчёркивание.');
    const sku=rawSku.toUpperCase();
    if(!name||points(name)>120)throw new Error('Введите название от 1 до 120 символов.');
    if(reorderAt===null)throw new Error('Порог должен быть целым числом от 0 до 1 000 000.');
    if(!editor.sku&&S.state.products.some(product=>product.sku===sku))throw new Error('Такой SKU уже есть. Откройте «Изменить» у существующей позиции.');
    return {sku,name,reorderAt};
  }
  function movementDraft(){
    const sku=value('event-sku'),kind=value('event-kind'),date=value('event-date'),
      quantity=integer(value('event-quantity'),kind==='correction'?-100000:1,100000),
      reference=normal(value('event-source')),note=normal(value('event-note').replace(/\r\n?/g,'\n'));
    if(!S.state.products.some(product=>product.sku===sku))throw new Error('Выберите существующий SKU.');
    if(!Object.hasOwn(K,kind))throw new Error('Выберите вид движения.');
    if(!dateOK(date))throw new Error('Укажите календарную дату.');
    if(quantity===null||quantity===0)throw new Error(kind==='correction'?'Корректировка требует ненулевого целого числа от −100 000 до +100 000.':'Движение требует положительного целого числа от 1 до 100 000.');
    if(!reference||points(reference)>120)throw new Error('Введите источник: от 1 до 120 символов.');
    if(kind==='correction'&&!note)throw new Error('Для корректировки нужна причина.');
    if(points(note)>240)throw new Error('Примечание: не более 240 символов.');
    return {sku,date,kind,quantity,reference,note};
  }
  function recordedMatch(type,draft){
    if(type==='sku')return S.state.products.some(product=>product.sku===draft.sku&&product.name===draft.name&&product.reorderAt===draft.reorderAt);
    return S.state.movements.some(move=>move.sku===draft.sku&&move.date===draft.date&&move.kind===draft.kind
      &&move.quantity===draft.quantity&&fold(move.reference)===fold(draft.reference)&&move.note===draft.note);
  }
  async function saveEditor(event,type){
    event.preventDefault();
    const editor=S.editor;
    if(editor?.type!==type||S.busy||!S.state)return;
    const outlet=`${type}-feedback`;
    let draft;
    try{draft=type==='sku'?productDraft(editor):movementDraft();}
    catch(error){text(outlet,error.message,'error');return;}
    const revision=editor.revision;
    setBusy(type);text(outlet,'Записываем локально…','busy');
    try{
      const response=await json(type==='sku'?'/api/products':'/api/movements',type==='sku'?'PUT':'POST',{revision,...draft});
      applyState(response);
      leaveEditor(type,true);
      text('status-bar',type==='sku'?'Позиция сохранена.':S.state.revision===revision?
        'Такое движение уже в журнале. Повторно не добавлено.':'Движение записано. Исходные события не изменены.','success');
    }catch(error){
      if(error.status===409||!(error instanceof HttpError)||error.status>=500){
        try{
          await readState();
          if(S.editor!==editor)return;
          if(!(error instanceof HttpError)&&recordedMatch(type,draft)){
            leaveEditor(type,true);text('status-bar','В журнале уже есть такая запись. Повторно не добавлено.','success');return;
          }
          editor.revision=S.state.revision;
          const toCompare=type==='sku'&&editor.sku&&S.state.products.find(product=>product.sku===editor.sku);
          const context=toCompare?` Сейчас сохранено: «${toCompare.name}», порог ${toCompare.reorderAt}.`:'';
          text(outlet,`${errorMessage(error)}${context} Ваш ввод сохранён.${S.state.revision!==revision?' Проверьте обновлённый журнал перед повтором.':''}`,'error');
        }catch(loadError){text(outlet,`${errorMessage(error)} Ваш ввод сохранён. Проверьте журнал перед повтором.`, 'error');}
      }else text(outlet,errorMessage(error),'error');
    }finally{if(S.busy===type)unsetBusy();}
  }
  async function showReplay(event){
    event.preventDefault();
    const date=value('replay-date');
    if(!S.state||S.busy||S.replay||!dateOK(date))return;
    const revision=S.state.revision,epoch=++S.replayVersion,controller=new AbortController();
    S.replay=controller;text('replay-feedback','Считаем остаток без записи…','busy');controls();
    try{
      const result=await json('/api/snapshot','POST',{revision,date},controller.signal);
      if(S.replayVersion!==epoch||value('replay-date')!==date||S.state.revision!==revision)return;
      if(result.revision!==revision||result.snapshot?.date!==date||!Array.isArray(result.snapshot.rows))throw new Error('Invalid snapshot');
      S.snapshot=result.snapshot;S.stockPage=0;renderStock();
      text('replay-feedback',`Показан остаток на ${date} включительно. Журнал не менялся.`,'success');
    }catch(error){
      if(S.replayVersion!==epoch||controller.signal.aborted)return;
      if(error.status===409){
        try{await readState();}catch(_error){/* Keep last usable workspace. */}
        S.snapshot=null;S.stockPage=0;renderStock();
        text('replay-feedback','Журнал изменился. Проверьте выбранную дату и рассчитайте снова.','error');
      }else text('replay-feedback',errorMessage(error),'error');
    }finally{if(S.replay===controller)S.replay=null;controls();}
  }
  function allDates(){
    if(S.busy||!S.state)return;
    invalidateReplay();S.snapshot=null;S.stockPage=0;
    if($('replay-date'))$('replay-date').value='';
    showDateValue('replay-date');
    text('replay-feedback','Показаны все записанные движения, включая будущие даты.','success');
    renderStock();controls();
  }
  function traceSelection(){
    const sku=value('trace-sku'),date=value('trace-date')||null;
    if(!S.state?.products.some(product=>product.sku===sku)||(date!==null&&!dateOK(date)))return null;
    return {sku,date};
  }
  function hideTrace(){
    S.trace=null;$('trace-list')?.replaceChildren();show('trace-result',false);
  }
  function invalidateTrace(notice='',state=''){
    S.traceVersion++;S.traceController?.abort();S.traceController=null;hideTrace();
    text('trace-feedback',notice,state);
  }
  function traceEdited(){
    const hadTrace=Boolean(S.trace||S.traceController);
    invalidateTrace(hadTrace?'Выбор изменился. Покажите историю для нового среза.':'');
    showDateValue('trace-date');controls();
  }
  function traceLine(row){
    const item=make('li','trace-row');item.dataset.movementId=row.id;item.dataset.kind=row.kind;
    const header=make('div','trace-row-head');
    const day=make('time','trace-row-date',row.date);day.dateTime=row.date;
    const kind=make('span','ledger-kind',K[row.kind]||row.kind);kind.dataset.kind=row.kind;
    header.append(day,kind,make('span','trace-meta',`№ ${number(row.sequence)}`));
    const metrics=make('dl','trace-metrics');
    for(const [label,amount,testClass] of [['До операции',row.before,'trace-before'],['Изменение',row.delta,'trace-delta'],['После операции',row.after,'trace-after']]){
      const group=make('div','trace-metric');
      const shown=(testClass==='trace-delta'&&amount>0?'+':'')+number(amount);
      group.append(make('dt','',label),make('dd',testClass,shown));metrics.append(group);
    }
    item.append(header,metrics,make('p','trace-reference',`Источник: ${row.reference}`));
    if(row.note)item.append(make('p','trace-note',row.note));
    return item;
  }
  function renderTrace(trace){
    const page=Math.floor(trace.offset/TRACE_PAGE)+1,pages=Math.max(1,Math.ceil(trace.total/TRACE_PAGE));
    text('trace-result-title',`История ${trace.sku} · ${trace.name}`);
    text('trace-balance',number(trace.onHand));
    text('trace-count',`${trace.date?`До ${trace.date} включительно`:'Все записанные даты'} · Движений: ${number(trace.total)}`);
    text('trace-page',`Страница ${page} из ${pages}`);
    $('trace-list')?.replaceChildren(...trace.rows.map(traceLine));
    show('trace-result',true);show('trace-empty',trace.rows.length===0);show('trace-pagination',pages>1);
  }
  async function requestTrace(offset,trigger){
    const query=traceSelection();
    if(!query||S.busy||S.traceController)return;
    if(offset&&(!S.trace||offset>=S.trace.total))return;
    const revision=S.state.revision,epoch=++S.traceVersion,controller=new AbortController();
    const focused=trigger===document.activeElement;
    let succeeded=false,stale=false;
    S.traceController=controller;
    text('trace-feedback','Читаем историю позиции без записи…','busy');controls();
    try{
      const {revision:version,trace}=await json('/api/trace','POST',{revision,...query,offset,limit:TRACE_PAGE},controller.signal);
      const active=traceSelection();
      if(controller.signal.aborted||S.traceVersion!==epoch||S.state.revision!==revision
        ||active?.sku!==query.sku||active.date!==query.date)return;
      if(version!==revision||trace?.sku!==query.sku||trace.date!==query.date||trace.offset!==offset
        ||trace.limit!==TRACE_PAGE||!Array.isArray(trace.rows)||trace.rows.length>TRACE_PAGE
        ||!Number.isInteger(trace.total)||trace.total<0||trace.total>5000)throw new Error('Invalid trace');
      S.trace=trace;renderTrace(trace);succeeded=true;
      text('trace-feedback','История показана. Журнал не менялся.','success');
    }catch(error){
      if(controller.signal.aborted||S.traceVersion!==epoch)return;
      if(error.status===409&&error.code==='stale'){
        hideTrace();
        text('trace-feedback','Журнал изменился. Проверяем актуальные данные…','busy');
        let newest;
        try{newest=await json('/api/state','GET',undefined,controller.signal);}
        catch(_error){/* Keep the entered SKU and date. */}
        const active=traceSelection();
        if(controller.signal.aborted||S.traceVersion!==epoch||active?.sku!==query.sku||active.date!==query.date)return;
        if(newest){
          try{applyState(newest);}catch(_error){/* Leave the last valid workspace rendered. */}
        }
        invalidateTrace('Журнал изменился. Код и дата сохранены; покажите историю заново.','error');stale=true;
      }else text('trace-feedback',errorMessage(error),'error');
    }finally{
      if(S.traceController===controller)S.traceController=null;
      controls();
      const active=traceSelection(),current=active?.sku===query.sku&&active.date===query.date;
      const ownsFocus=succeeded||stale||(!controller.signal.aborted&&S.traceVersion===epoch);
      if(current&&ownsFocus&&focused&&(document.activeElement===trigger||document.activeElement===document.body)){
        if(stale)$('trace-preview')?.focus({preventScroll:true});
        else if(succeeded&&trigger?.id!=='trace-prev'&&trigger?.id!=='trace-next')$('trace-result-title')?.focus();
        else if(succeeded&&trigger.disabled)$('trace-page')?.focus({preventScroll:true});
        else if(!trigger.disabled)trigger.focus({preventScroll:true});
      }
    }
  }
  function countLines(){return Array.from($('count-items')?.querySelectorAll('.count-line')||[]);}
  function countSelect(row){return row.querySelector('.count-sku');}
  function setCountChoices(){
    const products=S.state?.products||[],selects=countLines().map(countSelect);
    const catalogueKey=JSON.stringify(products.map(product=>[product.sku,product.name]));
    const chosen=new Set(selects.map(select=>select.value).filter(Boolean));
    for(const select of selects){
      const current=select.value;
      let catalogue=S.countOptions.get(select);
      if(catalogue?.key!==catalogueKey){
        const options=new Map(products.map(product=>[product.sku,new Option(`${product.sku} · ${product.name}`,product.sku)]));
        select.replaceChildren(new Option('Выберите SKU',''),...options.values());
        select.value=options.has(current)?current:'';
        catalogue={key:catalogueKey,options,disabled:new Set()};
        S.countOptions.set(select,catalogue);
      }
      const {options,disabled}=catalogue;
      for(const sku of disabled){
        if(!chosen.has(sku)||sku===current){options.get(sku).disabled=false;disabled.delete(sku);}
      }
      for(const sku of chosen){
        if(sku!==current&&!disabled.has(sku)&&options.has(sku)){options.get(sku).disabled=true;disabled.add(sku);}
      }
    }
  }
  function countControls(){
    const rows=countLines(),busy=S.busy==='count',available=S.state?.products.length||0;
    enabled('count-add',!busy&&rows.length<Math.min(MAX_COUNT_ROWS,available));
    enabled('count-clear',!busy);
    enabled('count-preview',available>0&&!S.busy&&!S.countController);
    enabled('count-commit',!S.busy&&Boolean(S.count?.preview.adjusted&&S.count.revision===S.state?.revision));
    for(const id of ['count-date','count-reference','count-note'])enabled(id,!busy);
    for(const row of rows){
      countSelect(row).disabled=busy||!available;
      row.querySelector('.count-counted').disabled=busy||!available;
      row.querySelector('.count-remove').disabled=busy||rows.length<=1;
    }
    $('count-form')?.setAttribute('aria-busy',String(busy||Boolean(S.countController)));
  }
  function countField(row,label,child){
    child.id=`count-dynamic-${++S.countSequence}`;
    child.required=true;
    const field=make('label','field');field.htmlFor=child.id;
    field.append(make('span','',label),child);row.append(field);
  }
  function makeCountLine(){
    const row=make('div','count-line count-editor');
    const sku=make('select','count-sku');
    sku.append(new Option('Выберите SKU',''));
    countField(row,'Позиция (SKU)',sku);
    const units=make('input','count-counted');
    units.type='text';units.inputMode='numeric';units.maxLength=10;
    countField(row,'Посчитано, ед.',units);
    const remove=button('button button-quiet count-remove','Убрать');
    row.append(remove);return row;
  }
  function hideCount(){
    S.count=null;$('count-list')?.replaceChildren();show('count-result',false);
  }
  function invalidateCount(notice='',state=''){
    S.countVersion++;S.countController?.abort();S.countController=null;hideCount();
    text('count-feedback',notice,state);
  }
  function countEdited(updateSkus=false){
    const pending=S.count||S.countController;
    invalidateCount(pending?'Ввод изменился. Перед записью проверьте пересчёт снова.':'');
    if(updateSkus)setCountChoices();
    showDateValue('count-date');controls();
  }
  function resetCount(resetFocus=false){
    invalidateCount();
    $('count-form')?.reset();
    if($('count-date'))$('count-date').value=isoToday();
    $('count-items')?.replaceChildren(makeCountLine());
    setCountChoices();showDateValue('count-date');controls();
    if(resetFocus)$('count-date')?.focus();
  }
  function countDraft(){
    const date=value('count-date'),reference=normal(value('count-reference')),
      note=normal(value('count-note').replace(/\r\n?/g,'\n'));
    if(!dateOK(date))throw new Error('Укажите календарную дату пересчёта.');
    if(!reference||points(reference)>120)throw new Error('Введите код пересчёта: от 1 до 120 символов.');
    if(!note||points(note)>240)throw new Error('Укажите причину пересчёта: от 1 до 240 символов.');
    const rows=countLines(),items=[],used=new Set();
    if(!rows.length||rows.length>MAX_COUNT_ROWS)throw new Error('Добавьте от 1 до 50 позиций.');
    for(const row of rows){
      const sku=countSelect(row).value;
      if(!S.state.products.some(product=>product.sku===sku))throw new Error('Выберите SKU для каждой строки.');
      if(used.has(sku))throw new Error('Каждый SKU можно посчитать только один раз.');
      const counted=integer(row.querySelector('.count-counted').value,0,MAX_COUNTED);
      if(counted===null)throw new Error('Посчитано: целое число от 0 до 500 000 000.');
      used.add(sku);items.push({sku,counted});
    }
    return {date,reference,note,items};
  }
  function renderCount(preview){
    text('count-totals',`Дата ${preview.date} включительно. Позиций: ${number(preview.total)}; корректировок: ${number(preview.adjusted)}; совпадает: ${number(preview.unchanged)}.`);
    const list=$('count-list');
    if(list)list.replaceChildren(...preview.rows.map(row=>{
      const item=make('li','count-result-row');item.dataset.sku=row.sku;item.dataset.changed=String(row.delta!==0);
      const title=make('strong','count-result-item',`${row.sku} · ${row.name}`);
      const stats=make('dl','count-metrics');
      for(const [label,qty,cls] of [['По журналу на дату',row.expected,'count-expected'],['Посчитано',row.counted,'count-observed'],['Поправка',row.delta,'count-delta']]){
        const block=make('div','count-metric');block.append(make('dt','',label),make('dd',cls,`${cls==='count-delta'&&qty>0?'+':''}${number(qty)}`));stats.append(block);
      }
      item.append(title,stats,make('p','helper count-impact',`По всем записям: ${number(row.currentBefore)} → ${number(row.currentAfter)}.`));
      return item;
    }));
    show('count-result',true);
  }
  async function previewCount(event){
    event.preventDefault();
    if(!S.state||S.busy||S.countController)return;
    let draft;
    try{draft=countDraft();}catch(error){text('count-feedback',error.message,'error');return;}
    invalidateCount();
    const revision=S.state.revision,epoch=S.countVersion,controller=new AbortController();
    const trigger=event.submitter||document.activeElement;
    const focused=trigger===document.activeElement;
    let success=false,refreshed=false;
    S.countController=controller;text('count-feedback','Проверяем пересчёт и все последующие остатки без записи…','busy');controls();
    try{
      const data=await json('/api/count/preview','POST',{revision,...draft},controller.signal);
      if(controller.signal.aborted||epoch!==S.countVersion||revision!==S.state.revision)return;
      const preview=data.preview;
      const intended=new Map(draft.items.map(item=>[item.sku,item.counted]));
      if(data.revision!==revision||preview?.date!==draft.date||preview.reference!==draft.reference||!Array.isArray(preview.rows)
        ||preview.rows.length!==draft.items.length||preview.total!==draft.items.length
        ||!Number.isInteger(preview.adjusted)||!Number.isInteger(preview.unchanged)||preview.adjusted<0||preview.unchanged<0
        ||preview.adjusted+preview.unchanged!==preview.total||typeof data.confirmation!=='string'
        ||new Set(preview.rows.map(row=>row.sku)).size!==intended.size
        ||!preview.rows.every(row=>intended.has(row.sku)&&intended.get(row.sku)===row.counted))throw new Error('Invalid count');
      S.count={draft,revision,confirmation:data.confirmation,preview};renderCount(preview);success=true;
      text('count-feedback',preview.adjusted?'Проверено. Корректировки появятся только после отдельной записи.':'Остатки совпадают. Записывать ничего не нужно.','success');
    }catch(error){
      if(controller.signal.aborted||epoch!==S.countVersion)return;
      if(error.status===409&&error.code==='stale'){
        hideCount();text('count-feedback','Журнал изменился. Проверяем актуальные данные…','busy');
        let newest;
        try{newest=await json('/api/state','GET',undefined,controller.signal);}catch(_error){/* Preserve fields. */}
        if(controller.signal.aborted||epoch!==S.countVersion)return;
        if(newest){try{applyState(newest);}catch(_error){/* Keep prior valid workspace. */}}
        text('count-feedback','Журнал изменился. Ввод сохранён; проверьте пересчёт снова.','error');refreshed=true;
      }else text('count-feedback',errorMessage(error),'error');
    }finally{
      if(S.countController===controller)S.countController=null;
      controls();
      if(focused&&(document.activeElement===trigger||document.activeElement===document.body)){
        if(success&&epoch===S.countVersion)$('count-result-title')?.focus();
        else if((refreshed||(!controller.signal.aborted&&epoch===S.countVersion))&&!trigger.disabled)trigger.focus({preventScroll:true});
      }
    }
  }
  async function commitCount(event){
    event.preventDefault();
    const plan=S.count;
    if(!plan?.preview.adjusted||!S.state||S.busy||plan.revision!==S.state.revision)return;
    let now;
    try{now=countDraft();}catch(error){text('count-feedback',error.message,'error');return;}
    if(JSON.stringify(now)!==JSON.stringify(plan.draft)){
      invalidateCount('Ввод изменился. Проверьте пересчёт снова.','error');controls();return;
    }
    setBusy('count');text('count-feedback','Записываем проверенные корректировки…','busy');
    try{
      const result=await json('/api/count','POST',{revision:plan.revision,...plan.draft,confirmation:plan.confirmation});
      applyState(result);
      resetCount();
      const adjusted=result.report?.adjusted??plan.preview.adjusted,unchanged=result.report?.unchanged??plan.preview.unchanged;
      text('count-feedback',`Записано корректировок: ${number(adjusted)}; без изменения: ${number(unchanged)}.`,'success');
      text('status-bar',`Пересчёт записан отдельными движениями: ${number(adjusted)}.`,'success');
    }catch(error){
      invalidateCount();
      if(error.status===409||!(error instanceof HttpError)||error.status>=500){
        try{await readState();}catch(_error){/* Preserve operator entry. */}
      }
      text('count-feedback',`${errorMessage(error)} Ввод сохранён; проверьте пересчёт снова.`, 'error');
    }finally{
      unsetBusy();
      if(document.activeElement===document.body)focus($('count-preview'),'count-summary');
    }
  }
  function periodScope(){
    const fromDate=value('period-from'),toDate=value('period-to'),sku=value('period-sku')||null;
    if(!dateOK(fromDate)||!dateOK(toDate)||fromDate>toDate)return null;
    if(sku&&!S.state?.products.some(product=>product.sku===sku))return null;
    return {fromDate,toDate,sku};
  }
  function samePeriod(a,b){
    return Boolean(a&&b&&a.fromDate===b.fromDate&&a.toDate===b.toDate&&a.sku===b.sku);
  }
  function periodIsCurrent(){
    return S.period&&S.period.revision===S.state?.revision&&samePeriod(periodScope(),S.period.result);
  }
  function periodControls(){
    const ready=Boolean(S.state&&!S.busy&&!S.periodController),current=periodIsCurrent(),
      yearFields=Boolean(value('period-from')&&value('period-to'));
    enabled('period-sku',Boolean(S.state?.products.length));
    enabled('period-preview',ready&&yearFields);
    enabled('period-clear',Boolean(value('period-from')||value('period-to')||value('period-sku')||S.period||S.periodController));
    enabled('period-export',ready&&Boolean(current));
    enabled('period-prev',ready&&Boolean(current)&&S.periodPage>0);
    enabled('period-next',ready&&Boolean(current)&&(S.periodPage+1)*PERIOD_PAGE<S.period?.result.rows.length);
    $('period-result')?.setAttribute('aria-busy',String(Boolean(S.periodController)));
  }
  function hidePeriod(){
    S.period=null;S.periodPage=0;
    $('period-list')?.replaceChildren();$('period-totals')?.replaceChildren();show('period-result',false);
  }
  function invalidatePeriod(notice='',state=''){
    S.periodVersion++;S.periodController?.abort();S.periodController=null;hidePeriod();
    text('period-feedback',notice,state);
  }
  function periodEdited(){
    const hasResult=Boolean(S.period||S.periodController);
    invalidatePeriod(hasResult?'Выбор изменился. Рассчитайте период заново перед выгрузкой.':'');
    showDateValue('period-from');showDateValue('period-to');controls();
  }
  function zeroOrPositiveInteger(value){return Number.isSafeInteger(value)&&value>=0;}
  function validPeriodResult(result,scope){
    const metrics=record=>PERIOD_METRICS.every(([key])=>zeroOrPositiveInteger(record?.[key]));
    if(!samePeriod(result,scope)||!Array.isArray(result.rows)||result.rows.length>500||!metrics(result.totals))return false;
    if(scope.sku&&(result.rows.length!==1||result.rows[0].sku!==scope.sku))return false;
    if(!scope.sku&&result.rows.length!==S.state.products.length)return false;
    const available=new Set(S.state.products.map(product=>product.sku));
    return new Set(result.rows.map(row=>row.sku)).size===result.rows.length&&
      result.rows.every(row=>available.has(row.sku)&&typeof row.name==='string'&&metrics(row));
  }
  function periodRow(row){
    const item=make('tr','period-row');item.dataset.sku=row.sku;item.setAttribute('role','row');
    const source=make('td','period-stock-info');source.setAttribute('role','rowheader');
    source.append(make('strong','period-sku-name',row.name),make('small','period-sku-code',row.sku));
    item.append(source);
    for(const [key,label] of PERIOD_METRICS){
      const cell=make('td','period-number');cell.dataset.metric=key;cell.setAttribute('role','cell');
      const caption=make('span','period-cell-label',label);caption.setAttribute('aria-hidden','true');
      cell.append(caption,make('strong','period-value',number(row[key])));item.append(cell);
    }
    return item;
  }
  function renderPeriodPage(){
    if(!S.period)return;
    const result=S.period.result,pages=Math.max(1,Math.ceil(result.rows.length/PERIOD_PAGE));
    S.periodPage=Math.min(S.periodPage,pages-1);
    $('period-list')?.replaceChildren(...result.rows.slice(S.periodPage*PERIOD_PAGE,(S.periodPage+1)*PERIOD_PAGE).map(periodRow));
    show('period-empty',!result.rows.length);show('period-pagination',pages>1);
    text('period-page',`Страница ${S.periodPage+1} из ${pages}`);
  }
  function renderPeriod(){
    const result=S.period.result;
    text('period-result-title','Остатки и движения за период');
    text('period-scope',`С ${result.fromDate} по ${result.toDate} включительно · ${result.sku||'Все позиции'} · Позиций: ${number(result.rows.length)}.`);
    const summary=$('period-totals');
    if(summary)summary.replaceChildren(...PERIOD_METRICS.map(([key,label])=>{
      const cell=make('div','period-metric');cell.dataset.metric=key;
      cell.append(make('dt','',label),make('dd','period-value',number(result.totals[key])));return cell;
    }));
    renderPeriodPage();show('period-result',true);
  }
  function periodOwns(scope,epoch,controller){
    return !controller.signal.aborted&&S.periodVersion===epoch&&samePeriod(periodScope(),scope);
  }
  async function periodStale(scope,epoch,controller,asCsv){
    hidePeriod();text('period-feedback','Журнал изменился. Проверяем актуальные данные…','busy');
    let newest;
    try{newest=await json('/api/state','GET',undefined,controller.signal);}catch(_error){/* Keep operator dates. */}
    if(!periodOwns(scope,epoch,controller))return false;
    if(newest){try{applyState(newest);}catch(_error){/* Keep last usable workspace. */}}
    text('period-feedback',`Журнал изменился. Даты и SKU сохранены; рассчитайте период заново.${asCsv?' Файл не скачан.':''}`,'error');
    return true;
  }
  async function runPeriod(event,asCsv=false){
    event.preventDefault();
    if(!S.state||S.busy||S.periodController)return;
    const scope=periodScope();
    if(!scope){
      if(!asCsv)text('period-feedback','Укажите обе календарные даты. Начало должно быть не позже конца.','error');
      return;
    }
    if(asCsv&&!periodIsCurrent())return;
    if(!asCsv)invalidatePeriod();
    const revision=S.state.revision,epoch=S.periodVersion,controller=new AbortController();
    const trigger=event.currentTarget?.id==='period-export'?event.currentTarget:(event.submitter||document.activeElement);
    const focused=trigger===document.activeElement;
    let success=false,stale=false;
    S.periodController=controller;
    text('period-feedback',asCsv?'Готовим CSV этого периода…':'Рассчитываем период без записи…','busy');controls();
    try{
      if(asCsv){
        const response=await fetchLocal('/api/period','POST',{revision,...scope,format:'csv'},controller.signal,'text/csv');
        const payload=await response.blob();
        if(!periodOwns(scope,epoch,controller)||S.state.revision!==revision||!periodIsCurrent())return;
        if(!/^text\/csv(?:;|$)/i.test(response.headers.get('Content-Type')||''))throw new Error('Expected CSV');
        downloadFile(payload,'stockroom-period.csv');
        text('period-feedback','CSV этого периода передан браузеру. Включены все позиции среза, не только текущая страница.','success');
      }else{
        const data=await json('/api/period','POST',{revision,...scope},controller.signal);
        if(!periodOwns(scope,epoch,controller)||S.state.revision!==revision)return;
        if(data.revision!==revision||!validPeriodResult(data.period,scope))throw new Error('Invalid period');
        S.period={revision,result:data.period};renderPeriod();
        text('period-feedback','Период рассчитан. Журнал не менялся.','success');
      }
      success=true;
    }catch(error){
      if(!periodOwns(scope,epoch,controller))return;
      if(error.status===409&&error.code==='stale')stale=await periodStale(scope,epoch,controller,asCsv);
      else text('period-feedback',errorMessage(error),'error');
    }finally{
      if(S.periodController===controller)S.periodController=null;
      controls();
      const owns=success||stale||periodOwns(scope,epoch,controller);
      if(owns&&samePeriod(periodScope(),scope)&&focused&&(document.activeElement===trigger||document.activeElement===document.body)){
        if(stale)$('period-preview')?.focus({preventScroll:true});
        else if(success&&!asCsv)$('period-result-title')?.focus();
        else if(!trigger.disabled)trigger.focus({preventScroll:true});
      }
    }
  }
  function downloadFile(blob,filename){
    const url=URL.createObjectURL(blob),link=make('a');
    link.href=url;link.download=filename;
    try{document.body.append(link);link.click();}
    finally{link.remove();setTimeout(()=>URL.revokeObjectURL(url),30_000);}
  }
  async function download(event,type,id){
    event.preventDefault();
    if(!S.state||S.busy||S.downloading.has(type)||$(id)?.getAttribute('aria-disabled')==='true')return;
    const revision=S.state.revision,dated=type==='display',backup=type==='backup',
      date=dated?(S.snapshot?.date||null):null,epoch=S.replayVersion;
    S.downloading.add(type);controls();
    try{
      const response=await fetchLocal(backup?'/api/backup':'/api/snapshot',backup?'GET':'POST',
        backup?undefined:{revision,date,format:'csv'},undefined,backup?'application/json':'text/csv');
      const blob=await response.blob();
      if(S.state.revision!==revision||(dated&&S.replayVersion!==epoch)){
        text('status-bar','Вид изменился во время выгрузки. Запустите её снова.','error');return;
      }
      if(!(backup?/^application\/json(?:;|$)/i:/^text\/csv(?:;|$)/i).test(response.headers.get('Content-Type')||''))throw new Error('Unexpected type');
      downloadFile(blob,backup?'stockroom-workspace.json':'stockroom-snapshot.csv');
      text('status-bar',backup?'JSON передан браузеру. Храните резервную копию локально.':
        `CSV передан браузеру: ${date?`остаток на ${date}`:'все даты'}, без фильтров таблицы.`,'success');
    }catch(error){
      if(error.status===409){
        try{await readState();}catch(_error){/* Keep last usable workspace. */}
        text('status-bar','Журнал изменился. Файл не скачан, сначала проверьте актуальные остатки.','error');
      }else text('status-bar',errorMessage(error),'error');
    }finally{S.downloading.delete(type);controls();}
  }
  function csvEdited(){
    const hadPreview=S.import||S.importController;
    S.fileVersion++;
    invalidateImport(hadPreview?'CSV изменился. Проверьте его снова перед импортом.':'');
    if(!hadPreview)text('import-feedback');
    controls();
  }
  async function selectCsvFile(){
    const picker=$('import-file'),file=picker?.files[0];
    if(!file||S.busy==='import')return;
    const turn=++S.fileVersion;
    if(file.size>MAX_CSV){
      picker.value='';text('import-filename');text('import-feedback','CSV больше 1 МиБ. Поле не изменено.','error');controls();return;
    }
    if(value('import-csv').trim()){
      picker.value='';text('import-filename');text('import-feedback','Поле уже заполнено. Очистите его перед заменой на содержимое файла.','error');controls();return;
    }
    invalidateImport();text('import-filename',file.name);
    try{
      const csv=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
      if(turn!==S.fileVersion)return;
      $('import-csv').value=csv;
      text('import-feedback','Файл загружен в поле. Проверьте его перед импортом.','success');
    }catch(error){
      if(turn!==S.fileVersion)return;
      picker.value='';text('import-filename');text('import-feedback','Файл не удалось прочитать как UTF-8. Поле не изменено.','error');
    }finally{if(turn===S.fileVersion)controls();}
  }
  function loadSample(){
    if(S.busy==='import'||!$('import-csv'))return;
    if(value('import-csv').trim()){
      text('import-feedback','Поле уже заполнено. Сначала очистите его, если хотите вставить пример.','error');return;
    }
    csvEdited();
    $('import-csv').value='sku,date,kind,quantity,reference,note\nSR-DEMO-1,2026-12-01,receipt,12,УЧЕБНЫЙ-ПРИХОД-1,Вымышленная поставка\nSR-DEMO-1,2026-12-02,sale,3,УЧЕБНАЯ-ПРОДАЖА-1,Вымышленная продажа';
    text('import-feedback','Учебный пример вставлен. Сначала добавьте SKU SR-DEMO-1, затем проверьте CSV.','success');
    controls();
  }
  function clearCsv(){
    if(S.busy==='import')return;
    S.fileVersion++;invalidateImport();
    if($('import-csv'))$('import-csv').value='';
    if($('import-file'))$('import-file').value='';
    text('import-filename');text('import-feedback','Поле CSV очищено. Журнал не менялся.','success');
    controls();focus($('import-csv'),'import-panel');
  }
  function drawImportPreview(preview){
    const region=$('import-result');if(!region)return;
    const summary=make('p','import-summary',`Строк ${number(preview.total)}. Новых: ${number(preview.added)}; точных повторов: ${number(preview.duplicates)}.`);
    const list=make('ol','import-rows');
    for(const row of preview.rows.slice(0,8)){
      const item=make('li','import-row');
      const content=make('span','import-row-text',`${row.date} · ${row.sku} · ${K[row.kind]||row.kind} · ${number(row.quantity)} · ${row.reference}`);
      const status=make('strong','import-row-status',row.status==='duplicate'?'Повтор':'Новое движение');
      status.dataset.state=row.status;
      item.append(content,status);list.append(item);
    }
    region.replaceChildren(summary);
    if(list.childElementCount)region.append(list);
    if(preview.total>list.childElementCount)region.append(make('p','helper',`Видны первые ${list.childElementCount} строк. Проверен весь CSV.`));
    show('import-result',true);
  }
  async function previewCsv(event){
    event?.preventDefault();
    if(!S.state||S.busy||S.importController)return;
    const csv=value('import-csv');
    if(!csv.trim())return;
    if(new TextEncoder().encode(csv).length>MAX_CSV){text('import-feedback','CSV больше 1 МиБ в UTF-8. Разбейте его на части.','error');return;}
    invalidateImport();
    const revision=S.state.revision,epoch=S.importVersion,controller=new AbortController();
    S.importController=controller;text('import-feedback','Проверяем весь CSV без записи…','busy');controls();
    try{
      const data=await json('/api/import/preview','POST',{revision,csv},controller.signal);
      if(controller.signal.aborted||S.importVersion!==epoch||csv!==value('import-csv')||S.state.revision!==revision)return;
      const preview=data.preview;
      if(data.revision!==revision||!Array.isArray(preview?.rows)||!Number.isInteger(preview.added)||typeof data.confirmation!=='string')throw new Error('Invalid preview');
      S.import={revision,csv,preview,confirmation:data.confirmation};drawImportPreview(preview);
      text('import-feedback',preview.added?'Проверка готова. Записи появятся только после «Добавить проверенные записи».':'Новых движений нет. Повторы не нужно импортировать.','success');
    }catch(error){
      if(controller.signal.aborted||S.importVersion!==epoch)return;
      if(error.status===409&&error.code==='stale'){
        try{await readState();}catch(_error){/* Retain the operator data. */}
        text('import-feedback','Журнал изменился. CSV сохранён в поле. Запустите проверку снова.','error');
      }else text('import-feedback',errorMessage(error),'error');
    }finally{if(S.importController===controller)S.importController=null;controls();}
  }
  async function commitCsv(event){
    event.preventDefault();
    const plan=S.import;
    if(!plan||S.busy||!S.state||plan.preview.added===0||S.state.revision!==plan.revision||value('import-csv')!==plan.csv)return;
    setBusy('import');text('import-feedback','Записываем проверенные движения одним импортом…','busy');
    try{
      const result=await json('/api/import','POST',{revision:plan.revision,csv:plan.csv,confirmation:plan.confirmation});
      applyState(result);
      invalidateImport();S.fileVersion++;
      $('import-csv').value='';if($('import-file'))$('import-file').value='';text('import-filename');
      const count=result.report?.added??plan.preview.added,ignored=result.report?.duplicates??plan.preview.duplicates;
      text('import-feedback',`Импорт завершён. Добавлено: ${number(count)}; пропущено повторов: ${number(ignored)}.`,'success');
      text('status-bar',`В журнал добавлено движений: ${number(count)}.`,'success');
    }catch(error){
      invalidateImport();
      if(error.status===409||!(error instanceof HttpError)||error.status>=500){
        try{await readState();}catch(_error){/* The exact CSV remains in the field. */}
      }
      text('import-feedback',`${errorMessage(error)} CSV не очищен. Проверьте его снова перед повтором.`, 'error');
    }finally{unsetBusy();}
  }

  addListener('reload-state','click',reload);
  addListener('sku-open','click',event=>openEditor('sku',event.currentTarget));
  addListener('event-open','click',event=>openEditor('event',event.currentTarget));
  addListener('stock-list','click',event=>{
    const trigger=event.target.closest('button[data-sku]');
    if(trigger)openEditor('sku',trigger,trigger.dataset.sku);
  });
  for(const type of ['sku','event']){
    addListener(`${type}-form`,'submit',event=>saveEditor(event,type));
    addListener(`${type}-close`,'click',()=>{if(S.busy!==type)leaveEditor(type);});
    addListener(`${type}-dialog`,'cancel',event=>{
      event.preventDefault();if(S.busy!==type)leaveEditor(type);
    });
    addListener(`${type}-dialog`,'close',()=>{
      if(!$(`${type}-dialog`)?.open&&S.editor?.type===type&&S.busy!==type)leaveEditor(type);
    });
  }
  addListener('event-kind','change',updateMovementHelp);
  for(const name of ['input','change'])addListener('event-date',name,()=>showDateValue('event-date'));
  addListener('stock-search','input',()=>{S.stockPage=0;renderStock();});
  addListener('stock-filter','change',()=>{S.stockPage=0;renderStock();});
  for(const [name,render] of [['stock',renderStock],['journal',renderJournal]]){
    const pageKey=`${name}Page`;
    for(const [direction,delta] of [['prev',-1],['next',1]])addListener(`${name}-${direction}`,'click',event=>{
      const trigger=event.currentTarget,focused=trigger===document.activeElement;
      S[pageKey]=Math.max(0,S[pageKey]+delta);render();
      if(focused&&trigger.disabled)$(`${name}-page`)?.focus({preventScroll:true});
    });
  }
  for(const id of ['journal-sku','journal-kind'])addListener(id,'change',()=>{S.journalPage=0;renderJournal();});
  addListener('replay-form','submit',showReplay);
  addListener('replay-preview','click',showReplay);
  addListener('replay-current','click',allDates);
  addListener('replay-date','change',()=>showDateValue('replay-date'));
  addListener('replay-date','input',()=>{
    showDateValue('replay-date');
    const hadPreview=Boolean(S.snapshot||S.replay);
    invalidateReplay(hadPreview?'Дата изменена. Остатки обновятся после нового расчёта.':'');
    if(!hadPreview)text('replay-feedback');controls();
  });
  addListener('trace-form','submit',event=>{
    event.preventDefault();requestTrace(0,event.submitter||document.activeElement);
  });
  addListener('trace-sku','change',traceEdited);
  addListener('trace-date','input',traceEdited);
  addListener('trace-date','change',()=>showDateValue('trace-date'));
  addListener('trace-clear','click',()=>{
    if($('trace-sku'))$('trace-sku').value='';
    if($('trace-date'))$('trace-date').value='';
    invalidateTrace('Выбор очищен. Журнал не менялся.','success');
    showDateValue('trace-date');controls();$('trace-sku')?.focus();
  });
  for(const [direction,delta] of [['prev',-TRACE_PAGE],['next',TRACE_PAGE]])addListener(`trace-${direction}`,'click',event=>{
    if(S.trace)requestTrace(Math.max(0,S.trace.offset+delta),event.currentTarget);
  });
  addListener('count-form','submit',previewCount);
  addListener('count-date','input',()=>countEdited());
  addListener('count-date','change',()=>showDateValue('count-date'));
  addListener('count-reference','input',()=>countEdited());
  addListener('count-note','input',()=>countEdited());
  addListener('count-items','input',event=>{if(event.target.matches('.count-counted'))countEdited();});
  addListener('count-items','change',event=>{if(event.target.matches('.count-sku'))countEdited(true);});
  addListener('count-items','click',event=>{
    const remove=event.target.closest('.count-remove'),rows=countLines();
    if(!remove||S.busy==='count'||rows.length<2)return;
    const selected=remove.closest('.count-line'),index=rows.indexOf(selected);
    selected.remove();countEdited(true);
    focus(countSelect(rows[index+1]||rows[index-1]),'count-add');
  });
  addListener('count-add','click',()=>{
    if(S.busy==='count'||countLines().length>=Math.min(MAX_COUNT_ROWS,S.state?.products.length||0))return;
    const row=makeCountLine();$('count-items')?.append(row);countEdited(true);countSelect(row).focus();
  });
  addListener('count-clear','click',()=>{
    if(S.busy==='count')return;
    resetCount(true);text('count-feedback','Ввод очищен. Журнал не менялся.','success');
  });
  addListener('count-commit','click',commitCount);
  addListener('period-form','submit',event=>runPeriod(event));
  addListener('period-export','click',event=>runPeriod(event,true));
  addListener('period-sku','change',periodEdited);
  for(const id of ['period-from','period-to']){
    addListener(id,'input',periodEdited);
    addListener(id,'change',()=>{
      if((S.period&&!periodIsCurrent())||S.periodController)periodEdited();
      else{showDateValue(id);controls();}
    });
  }
  addListener('period-clear','click',()=>{
    for(const id of ['period-from','period-to','period-sku'])if($(id))$(id).value='';
    invalidatePeriod('Выбор очищен. Журнал не менялся.','success');
    showDateValue('period-from');showDateValue('period-to');controls();$('period-from')?.focus();
  });
  for(const [direction,delta] of [['prev',-1],['next',1]])addListener(`period-${direction}`,'click',event=>{
    if(!periodIsCurrent())return;
    const trigger=event.currentTarget,focused=trigger===document.activeElement;
    S.periodPage=Math.max(0,S.periodPage+delta);renderPeriodPage();controls();
    if(focused&&trigger.disabled)$('period-page')?.focus({preventScroll:true});
  });
  for(const [id,type] of [['snapshot-export','display'],['export-current','all'],['backup-download','backup']]){
    addListener(id,'click',event=>download(event,type,id));
  }
  addListener('import-form','submit',event=>{if(event.submitter===$('import-commit'))commitCsv(event);else event.preventDefault();});
  addListener('import-csv','input',csvEdited);
  addListener('import-file','change',selectCsvFile);
  addListener('import-sample','click',loadSample);
  addListener('import-preview','click',previewCsv);
  addListener('import-clear','click',clearCsv);
  const panels=new Set(['trace-panel','count-panel','period-panel','import-panel','files-panel']);
  function openPanel(id,focusSummary){
    if(!panels.has(id))return;
    const panel=$(id);if(!(panel instanceof HTMLDetailsElement))return;
    panel.open=true;
    if(focusSummary)panel.querySelector(':scope > summary')?.focus({preventScroll:true});
  }
  document.addEventListener('click',event=>{
    const link=event.target.closest('a[data-open-panel]');
    if(!link||!panels.has(link.dataset.openPanel))return;
    const target=$(link.dataset.openPanel)?.querySelector(':scope > summary');
    if(link.hash!==`#${target?.id}`&&link.hash!==`#${link.dataset.openPanel}`)return;
    openPanel(link.dataset.openPanel,true);
  });
  function revealHash(){
    const id=location.hash.slice(1);
    for(const panel of panels){if(id===panel||id===$(panel)?.querySelector(':scope > summary')?.id)openPanel(panel,false);}
  }
  window.addEventListener('hashchange',revealHash);revealHash();
  showDateValue('replay-date');showDateValue('period-from');showDateValue('period-to');
  if($('count-items'))resetCount();
  controls();reload();
})();
