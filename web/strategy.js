"use strict";
globalThis.strategyManager=async function(el,p,active,action,ui){
  const {send,esc,num,rub,pct,date,weight,balance,parse,message}=ui;
  const call=(a,data={})=>send(p.account,a,data);
  const kind={share:"Акции",etf:"Фонды",bond:"Облигации"};
  const get=s=>el.querySelector(s);
  const btn=(id,text,cls="")=>'<button type="button" data-sm="'+id+'" class="'+cls+'">'+text+'</button>';
  const opt=(v,text,selected)=>'<option value="'+esc(v)+'" '+(selected?"selected":"")+'>'+esc(text)+'</option>';
  const link=a=>a.url?'<a target="_blank" rel="noopener noreferrer" href="'+esc(a.url)+'">'+esc(a.ticker)+' ↗</a>':esc(a.ticker||"Без тикера");
  const label=a=>link(a)+' · '+esc(a.board||"Без режима")+(a.isin?' · '+esc(a.isin):"")+(a.lot?' · '+num(a.lot)+' шт. в лоте':"");
  let model;
  try{model=await call("manage");}
  catch(e){if(active())el.innerHTML='<h2 id="dialog-title">Стратегия недоступна</h2><p>'+esc(e.message)+'</p>';return;}
  if(!active())return;
  const history=[],cache=new Map();
  function unpack(m){
    return {draft:structuredClone(m.definition),inputs:m.weights.map(weight),locked:[],source:m.source,positions:m.positions,incomplete:m.incomplete,total:m.source===model.version?p.total:null};
  }
  let state=unpack(model), tab=action==="discover"?"add":"targets", page=0,seq=0,timer,selected=null;
  const groups=()=>state.draft.groups;
  const account=id=>model.accounts.find(x=>x.id===id)?.name||"Счёт недоступен";
  const used=uid=>groups().some(g=>g.assets.some(a=>a.uid===uid));
  const accounts=()=>model.accounts.filter(a=>a.core||state.draft.extra.includes(a.id));
  const positionValue=a=>a.holdings.reduce((s,h)=>s+Number(h.value),0);
  function payload(){
    const definition={...state.draft,groups:groups().map(g=>({...g,assets:g.assets.map(({uid,buy})=>({uid,buy}))}))};
    return {version:model.version,definition,weights:state.inputs.map(parse)};
  }
  const before=JSON.stringify(payload());
  const changed=()=>before!==JSON.stringify(payload());
  function remember(){
    if(history.length>=50)history.shift();
    history.push(structuredClone(state));
  }
  function remove(i){
    groups().splice(i,1);state.inputs.splice(i,1);
    state.locked=state.locked.filter(k=>k!==i).map(k=>k>i?k-1:k);
  }
  function addGroup(a,name,value){
    state.locked.push(groups().length);
    groups().push({assets:[{...a,buy:true}],name,route:""});
    state.inputs.push(value);
  }
  function checkSum(){
    const weights=state.inputs.map(parse);
    const delta=1000000-weights.reduce((s,x)=>s+x,0);
    return {delta,weights,valid:Number.isFinite(delta)};
  }
  function route(g){
    const k=g.assets[0].kind;
    return k==="bond"?"ИИС → счёт фондов после 400 000 ₽":account(model.roles[k==="share"?"stocks":"funds"]);
  }
  function controls(g,i){
    return '<div class="sm-config"><label>Название цели<input maxlength="100" data-name="'+i+'" value="'+esc(g.name)+'"></label>'+
      '<label>Где докупать<select data-route="'+i+'">'+opt("","По умолчанию · "+route(g),!g.route)+
      accounts().map(a=>opt(a.id,a.name,g.route===a.id)).join("")+'</select></label></div>'+
      (g.route?'<small>Для этой цели выбран только указанный счёт. Общие правила очередности ИИС здесь не действуют.</small>':"")+
      '<p>Все бумаги входят в общую долю. Цель делится поровну между отмеченными для докупки.</p>'+
      g.assets.map((a,j)=>'<div class="sm-asset"><div>'+label(cache.get(a.uid)||a)+'<small id="sm-info-'+i+'-'+j+'">'+esc(a.name||kind[a.kind])+'</small></div>'+
      '<label><input type="checkbox" data-buy="'+i+':'+j+'" '+(a.buy?"checked":"")+'> Докупать</label>'+
      btn('info:'+i+':'+j,'Сведения')+(g.assets.length>1?btn("split:"+i+":"+j,"Выделить")+btn("drop:"+i+":"+j,"Убрать","sm-danger"):"")+'</div>').join("")+
      '<div class="sm-row">'+(groups().some(h=>h!==g&&h.assets[0].kind===g.assets[0].kind)?
      '<label>Объединить с <select data-merge="'+i+'">'+opt("","Выберите цель",true)+groups().map((h,j)=>j!==i&&h.assets[0].kind===g.assets[0].kind?opt(j,h.name,false):"").join("")+'</select></label>'+btn("merge:"+i,"Объединить")+'<small>Доли сложатся. Счёт покупки будет взят из выбранной цели.</small>':"")+
      (groups().length>1?btn("remove:"+i,"Удалить цель","sm-danger"):"")+'</div>';
  }
  function targets(){
    return '<p class="sm-tip">Раскройте цель, чтобы изменить состав или счёт покупки.</p>'+
    groups().map((g,i)=>'<div class="sm-target"><div class="sm-entry"><button type="button" aria-expanded="false" aria-controls="sm-detail-'+i+'" data-sm="toggle:'+i+'"><b>'+esc(g.name)+'</b><small>'+
      g.assets.map(a=>esc(a.ticker)).join(" + ")+' · '+esc(g.route?account(g.route):route(g))+'</small></button>'+
      '<label class="sm-percent"><small>Цель</small><span><input data-weight="'+i+'" aria-label="'+esc(g.name)+', доля в процентах" inputmode="decimal" value="'+esc(state.inputs[i])+'"> %</span></label>'+
      '<div class="sm-impact" data-impact="'+i+'"></div></div><div hidden id="sm-detail-'+i+'" class="sm-detail"></div></div>').join("");
  }
  function cards(list,held){
    return list.map(a=>{
      const hidden=state.draft.ignored.includes(a.uid);
      const key=esc(encodeURIComponent(a.uid));
      return '<div class="sm-asset"><div><b>'+esc(a.name||a.ticker||"Бумага")+'</b><small>'+label(a)+' · '+esc(kind[a.kind])+'</small>'+
        (a.holdings?'<small>'+a.holdings.map(h=>esc(account(h.account))).join(" + ")+' · '+rub(positionValue(a))+(Number(state.total)>0?" · "+pct(100*positionValue(a)/state.total):"")+'</small>':"")+'</div>'+
        (used(a.uid)?'<small>Уже в стратегии</small>':(held?btn("hide:"+key,hidden?"Вернуть":"Игнорировать"):"")+btn("pick:"+key,"Добавить"))+'</div>';
    }).join("");
  }
  function owned(){
    if(state.incomplete)return "<p>Не удалось оценить все позиции. Проверьте подключённые счета.</p>";
    const outside=state.positions.filter(a=>!used(a.uid));
    const fresh=outside.filter(a=>!state.draft.ignored.includes(a.uid));
    const hidden=outside.filter(a=>state.draft.ignored.includes(a.uid));
    return '<h3>Уже на счетах · '+fresh.length+'</h3>'+ (cards(fresh,true)||"<p>Все доступные позиции разобраны.</p>")+
      (hidden.length?'<details><summary>Скрытые · '+hidden.length+'</summary>'+cards(hidden,true)+'</details>':"");
  }
  function additions(){
    return '<div class="sm-search"><label>Поиск в Т‑Инвестициях<input id="sm-query" type="search" placeholder="Название или тикер" maxlength="100"></label>'+btn("find","Найти")+'</div>'+
      '<div id="sm-results" aria-live="polite"></div><div id="sm-owned">'+owned()+'</div>';
  }
  function choose(a){
    const matches=groups().map((g,i)=>g.assets[0].kind===a.kind?opt(i,g.name,false):"").join("");
    return btn("add","← К поиску")+'<h3>'+esc(a.name)+'</h3><p>'+label(a)+'</p>'+
      '<label>Куда добавить<select id="sm-group">'+opt("","Новая цель",true)+matches+'</select></label>'+
      '<label id="sm-new">Целевая доля, %<input id="sm-share" inputmode="decimal" placeholder="0,00"></label>'+
      '<label id="sm-use" hidden><input type="checkbox" id="sm-buy" '+(a.tradable?"checked":"disabled")+'> Докупать эту бумагу в группе</label>'+
      '<p>'+(a.tradable?"Остальные доли можно пересчитать пропорционально.":"Покупка недоступна. Можно учитывать позицию в существующей группе.")+'</p>'+btn("insert","Добавить в черновик","sm-primary");
  }
  function accountPanel(){
    const unavailable=state.draft.extra.filter(id=>!model.accounts.some(a=>a.id===id));
    return '<p>Основные счета задают правила по умолчанию. Дополнительный счёт участвует в общей оценке. Для докупки выберите его в настройках цели. В бюджет попадут только новые взносы.</p>'+
      [...model.accounts,...unavailable.map(id=>({id,name:"Счёт недоступен"}))].map(a=>
      '<label class="sm-asset"><input type="checkbox" data-account="'+esc(a.id)+'" '+(a.core?"checked disabled":state.draft.extra.includes(a.id)?"checked":"")+'><span>'+esc(a.name)+'<small>'+
      (a.core?"Основной":a.type?.endsWith("_IIS")?"Дополнительный ИИС":"Дополнительный счёт")+'</small></span></label>').join("");
  }
  function revisions(){
    return '<p>Версия открывается как черновик. Восстановятся состав, счета, правила и доли. Заявки не создаются.</p>'+
      model.history.map(h=>'<div class="sm-row"><b>Версия '+h.version+'</b>'+date(h.date)+btn("load:"+h.version,"В черновик")+'</div>').join("");
  }
  function draw(next=tab,expand=-1){
    page++;tab=next;
    el.innerHTML='<h2 id="dialog-title" tabindex="-1">Стратегия докупки</h2><small>Версия '+model.version+(state.source!==model.version?" · Черновик из версии "+state.source:"")+'</small>'+
      '<div class="sm-nav">'+[["targets","Цели"],["add","Добавить"],["accounts","Счета"],["versions","История"]].map(([k,n])=>btn(k,n,tab===k||tab==="pick"&&k==="add"?"sm-on":"")).join("")+'</div>'+
      '<div class="sm-bar"><div class="sm-row"><b id="rp-total"></b>'+btn("balance","Распределить остаток")+btn("undo","Отменить правку")+btn("save","Сохранить стратегию","sm-primary")+'</div>'+
      '<div id="rp-preview" role="status"></div><div id="sm-error" role="alert"></div></div>'+
      (tab==="targets"?targets():tab==="accounts"?accountPanel():tab==="versions"?revisions():tab==="pick"?choose(selected):additions());
    if(expand>=0)toggle(expand);
    const target=expand>=0?get('[data-weight="'+expand+'"]'):get("#sm-query")||get("#dialog-title");
    target.focus({preventScroll:true});
    if(expand>=0)target.scrollIntoView({block:"center"});else el.closest("dialog").scrollTop=0;
    refresh();
  }
  function toggle(i){
    const node=get("#sm-detail-"+i),control=get('[data-sm="toggle:'+i+'"]');
    node.hidden=!node.hidden;
    control.setAttribute("aria-expanded",String(!node.hidden));
    if(!node.hidden)node.innerHTML=controls(groups()[i],i);
  }
  const error=text=>{if(active()&&get("#sm-error"))get("#sm-error").textContent=text;};
  function refresh(){
    const id=++seq;
    clearTimeout(timer);
    const {delta,weights,valid}=checkSum();
    error("");
    const save=get('[data-sm="save"]'),preview=get("#rp-preview");
    save.disabled=true;
    get(".sm-bar").classList.toggle("sm-quiet",!changed()&&(tab==="add"||tab==="pick"||tab==="versions"));
    get('[data-sm="undo"]').disabled=!history.length;
    get('[data-sm="balance"]').disabled=!valid||delta===0||!balance(weights,new Set(state.locked));
    get("#rp-total").textContent=!valid?"Допустимо от 0 до 100%":delta===0?"Итого 100%":(delta>0?"Добавьте ":"Уберите ")+weight(Math.abs(delta))+" п. п.";
    el.querySelectorAll("[data-weight]").forEach((n,i)=>{
      n.setAttribute("aria-invalid",String(!Number.isFinite(weights[i])));
      get('[data-impact="'+i+'"]').textContent="";
    });
    const invalid=groups().some(g=>!g.name.trim()||!g.assets.some(a=>a.buy));
    preview.textContent=invalid?"Укажите название и хотя бы одну бумагу для докупки в каждой цели.":delta===0?"Сверяем доли…":"Для сохранения нужна сумма 100%.";
    if(delta!==0||invalid)return;
    timer=setTimeout(async()=>{
      if(!active()||id!==seq)return;
      try{
        const next=await call("propose",payload());
        if(!active()||id!==seq)return;
        const updated=state.incomplete||next.total!==state.total||JSON.stringify(next.positions)!==JSON.stringify(state.positions);
        state.positions=next.positions;state.total=next.total;state.incomplete=false;
        if(updated&&get("#sm-owned"))get("#sm-owned").innerHTML=owned();
        preview.textContent="Портфель "+rub(next.total)+(next.synced?" · На покупку "+rub(p.cost||0)+" → "+rub(next.cost)+" · Резерв "+rub(next.fee)+" · Останется "+rub(next.left):" · Доли можно сохранить. Лоты пересчитаются после сверки счетов.");
        for(const r of next.rows){
          const field=get('[data-impact="'+r.index+'"]');
          if(!field)continue;
          const original=model.definition.groups.filter(g=>g.assets.some(a=>groups()[r.index].assets.some(x=>x.uid===a.uid)));
          const oldWeight=original.reduce((s,g)=>s+model.weights[model.definition.groups.indexOf(g)],0);
          const cell=(name,v)=>'<span><small>'+name+'</small>'+esc(v)+'</span>';
          const previous=oldWeight===weights[r.index]?"":" · было "+weight(oldWeight)+"%";
          const lots=r.orders.map(o=>o.ticker+" × "+o.lots).join(", ");
          field.innerHTML=cell("Факт",pct(100*r.value/next.total))+cell("До цели",rub(r.gap))+
            cell("Купить, лоты",lots||"—");
          field.closest(".sm-entry").querySelector(".sm-percent small").textContent="Цель"+previous;
          if(next.synced&&next.budget>0&&!lots)field.lastElementChild.title=message(r.reason);
        }
        save.disabled=!changed()||tab==="pick";
      }catch(e){if(id===seq&&active()){preview.textContent=e.message;get(".sm-bar").classList.remove("sm-quiet");}}
    },250);
  }
  async function click(b){
    const [cmd,key,part]=b.dataset.sm.split(":"),i=Number(key),j=Number(part),g=groups()[i];
    const current=page;
    const fresh=()=>active()&&current===page;
    error("");
    if(["targets","add","accounts","versions"].includes(cmd)){draw(cmd);return;}
    if(cmd==="toggle"){toggle(i);return;}
    if(cmd==="undo"){state=history.pop();draw(tab==="pick"?"add":tab);return;}
    if(cmd==="balance"){remember();state.inputs=balance(state.inputs.map(parse),new Set(state.locked)).map(weight);draw();return;}
    if(cmd==="save"){
      el.inert=true;
      try{
        const result=await call("apply",payload());
        if(!fresh())return;
        ++seq;
        el.innerHTML='<h2 id="dialog-title">Стратегия сохранена</h2><p>Версия '+result.version+'. Планы обновятся при сверке счетов. Заявки не отправлены.</p>'+btn("close","Готово");
        get("button").focus();
      }finally{if(active())el.inert=false;}
      return;
    }
    if(cmd==="close"){el.closest("dialog").close();return;}
    if(cmd==="load"){
      const saved=await call("manage",{version:i});
      if(fresh()){remember();state=unpack(saved);draw("targets");}return;
    }
    if(cmd==="find"){
      const query=get("#sm-query").value.trim(),box=get("#sm-results");
      if(!query){error("Введите название или тикер.");return;}
      box.textContent="Ищем в Т‑Инвестициях…";
      try{
        const {items}=await call("search",{query});
        if(fresh())box.innerHTML=cards(items,false)||"<p>Подходящих бумаг нет. Попробуйте другой тикер.</p>";
      }catch(e){if(fresh())box.textContent=e.message;}
      return;
    }
    if(cmd==="info"||cmd==="pick"){
      const uid=cmd==="info"?g.assets[j].uid:decodeURIComponent(key);
      const asset=await call("inspect",{uid});
      if(!fresh())return;
      cache.set(uid,asset);
      if(cmd==="pick"){selected=asset;draw("pick");}
      else {const info=get("#sm-info-"+key+"-"+part);if(info)info.textContent=asset.name+" · "+asset.isin+" · "+asset.lot+" шт. в лоте"+(asset.tradable?"":" · Покупка недоступна");}
      return;
    }
    if(cmd==="insert"){
      const choice=get("#sm-group").value,amount=get("#sm-share").value,uid=selected.uid;
      if(choice===""&&(!selected.tradable||!Number.isFinite(parse(amount)))){error(selected.tradable?"Укажите долю от 0 до 100%.":message("unavailable_asset"));return;}
      remember();
      state.draft.ignored=state.draft.ignored.filter(v=>v!==uid);
      if(choice==="")addGroup(selected,selected.name.slice(0,100),amount);
      else groups()[Number(choice)].assets.push({...selected,buy:get("#sm-buy").checked});
      draw("targets",choice===""?groups().length-1:Number(choice));return;
    }
    if(cmd==="hide"){
      const uid=decodeURIComponent(key),list=state.draft.ignored;
      remember();state.draft.ignored=list.includes(uid)?list.filter(v=>v!==uid):[...list,uid];draw();return;
    }
    if(cmd==="merge"){
      const select=get('[data-merge="'+i+'"]');
      if(select.value===""){error("Выберите вторую цель.");return;}
      const to=Number(select.value),sum=parse(state.inputs[i])+parse(state.inputs[to]);
      if(!Number.isFinite(sum)||sum>1000000){error("Проверьте доли объединяемых целей.");return;}
      remember();groups()[to].assets.push(...g.assets);state.inputs[to]=weight(sum);remove(i);
      draw("targets",to>i?to-1:to);return;
    }
    if(cmd==="remove"){remember();remove(i);draw();return;}
    if(cmd==="split"||cmd==="drop"){
      remember();const [a]=g.assets.splice(j,1);
      if(!g.assets.some(x=>x.buy))error("Выберите бумагу для докупки.");
      if(cmd==="split")addGroup(a,a.name||a.ticker,"0");
      draw("targets",cmd==="split"?groups().length-1:i);
    }
  }
  const controller=new AbortController(),opts={signal:controller.signal};
  el.closest("dialog").addEventListener("close",()=>{clearTimeout(timer);controller.abort();},{once:true});
  el.addEventListener("click",async e=>{
    const b=e.target.closest("button[data-sm]");
    if(!b||b.disabled)return;
    const current=page;
    b.disabled=true;
    try{await click(b);}catch(ex){if(current===page)error(ex.message);}
    finally{if(b.isConnected)b.disabled=false;}
  },opts);
  el.addEventListener("keydown",e=>{
    if(e.target.id==="sm-query"&&e.key==="Enter"){e.preventDefault();get('[data-sm="find"]').click();}
  },opts);
  el.addEventListener("input",e=>{
    const d=e.target.dataset;
    if(d.weight!==undefined){
      remember();const i=Number(d.weight);state.inputs[i]=e.target.value;if(!state.locked.includes(i))state.locked.push(i);refresh();
    }else if(d.name!==undefined){remember();groups()[Number(d.name)].name=e.target.value;get('[data-sm="toggle:'+d.name+'"] b').textContent=e.target.value;refresh();}
  },opts);
  el.addEventListener("change",e=>{
    const t=e.target,d=t.dataset;
    if(t.id==="sm-group"){get("#sm-use").hidden=t.value==="";get("#sm-new").hidden=t.value!=="";return;}
    if(d.account!==undefined){
      if(!t.checked&&groups().some(g=>g.route===d.account)){
        t.checked=true;error("Сначала измените счёт покупки у связанных целей.");return;
      }
      remember();state.draft.extra=t.checked?[...state.draft.extra,d.account]:state.draft.extra.filter(id=>id!==d.account);refresh();
    }else if(d.route!==undefined){
      remember();const i=Number(d.route);groups()[i].route=t.value;draw("targets",i);
    }else if(d.buy!==undefined){
      const [i,j]=d.buy.split(":").map(Number);remember();groups()[i].assets[j].buy=t.checked;refresh();
    }
  },opts);
  draw();
};
