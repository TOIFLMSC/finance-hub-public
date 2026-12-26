"use strict";
(() => {
  const path="/api/invest/replenishment";
  const esc=v=>String(v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const num=(v,n=2)=>Number(v).toLocaleString("ru-RU",{maximumFractionDigits:n});
  const rub=v=>num(v)+" ₽", pct=v=>num(v,4)+"%", weight=v=>num(v/10000,4);
  const date=v=>new Date(v).toLocaleString("ru-RU",{timeZone:"Europe/Moscow",dateStyle:"short",timeStyle:"short"})+" МСК";
  const messages={
    balance:"Сверяем зачисление и доступный остаток у брокера.",sync:"Сверяем позиции и журнал операций.",
    ledger:"Журнал операций ещё неполный.",valuation:"Не удалось сверить стоимость позиций трёх счетов.",
    ambiguous:"Похожий вывод на другом счёте. Требуется сверка перевода.",
    account:"Один из счетов стратегии недоступен.",identity:"Проверьте привязку инструментов стратегии.",
    stale:"Обновляем цены и позиции.",disabled:"Для торговли нужен отдельный ключ. Заявки не отправлены.",
    changed:"Условия изменились. Закройте окно и проверьте обновлённый план.",
    expired:"Подтверждение истекло или уже использовано. Проверьте журнал перед новой покупкой.",
    trade_access:"Нет торгового доступа к этому счёту.",commission:"Расходы превышают резерв. Покупка остановлена.",
    active:"На счёте есть активные заявки. Дождитесь завершения.",pending:"Сверяем предыдущие заявки с брокером.",
    price:"Стоимость не совпала с оценкой брокера.",buying_power:"Недостаточно собственных средств.",
    rate_limit:"Пауза по лимиту запросов брокера.",conflict:"Доли изменены в другой вкладке. Откройте актуальную версию.",
    weights:"Проверьте доли и сумму 100%.",quote:"Нет свежей цены или торги недоступны",met:"Общая цель достигнута",
    priority:"Сначала покупки на ИИС",threshold:"ОФЗ доступны после достижения годовой цели ИИС",
    lot:"Лот превышает недовес или доступный бюджет",other:"Покупка на другом счёте",
    blocked:"Свободные деньги временно недоступны.",empty:"Новых средств для докупки нет.",
  };
  const states={EXPIRED:"Срок истёк до отправки",UNKNOWN:"Исход неизвестен",FILL:"Исполнено",PARTIALLYFILL:"Частично исполнено",NEW:"Принято",CANCELLED:"Отменено",REJECTED:"Отклонено"};
  const message=k=>messages[k]||"Пока не удалось сверить данные с брокером.";
  async function read(account){
    try{
      const response=await fetch(path+"?account="+encodeURIComponent(account));
      if(response.ok)return await response.json();
    }catch{ /* existing overview remains usable */ }
    return {state:"sync"};
  }
  async function send(account,action,data){
    const res=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Finance-Action":"replenishment"},
      body:JSON.stringify({account,action,...data})});
    const value=await res.json();
    if(!res.ok) throw Error(message(value.error));
    return value;
  }
  function badge(p){
    if(!p || p.state==="empty")return "";
    return '<small class="rp-badge">'+(p.state==="ready"?"На докупку · "+rub(p.budget):message(p.state))+"</small>";
  }
  const row=(title,value)=>'<div class="rp-line"><span>'+title+'</span><strong>'+value+'</strong></div>';
  const button=(action,label,disabled=false)=>'<button type="button" data-plan-action="'+action+'" '+(disabled?"disabled":"")+'>'+label+'</button>';
  const metric=(title,n)=>'<div><small>'+title+'</small><strong>'+rub(n)+'</strong></div>';
  function receipts(list){
    return list?.length?'<section class="rp-receipts"><h3>Заявки · '+date(list[0].created)+'</h3>'+list.map(r=>
      row(esc(r.ticker),esc(states[r.state]||"Сверяем")+" · "+num(r.done)+" из "+num(r.lots))).join("")+"</section>":"";
  }
  function breakdown(r,p){
    const lots=r.orders.map(o=>esc(o.ticker)+" · "+num(o.lots)+" лот. × "+num(o.lot)+" шт."+(o.change==null?"":" · "+pct(o.change)+" за день")).join("<br>");
    const ratio=n=>pct(100*Number(n)/Number(p.total));
    return '<details data-rp-index="'+r.index+'"><summary><span><b>'+esc(r.name)+'</b><small>'+lots+'</small></span>'+
      '<span><small>До цели</small>'+rub(r.gap)+'</span><span><small>Доля после / цель</small>'+ratio(r.after)+' / '+ratio(r.target)+
      '<progress max="100" value="'+Math.min(100,r.after*100/r.target)+'" aria-hidden="true"></progress></span><strong>'+rub(r.cost)+'</strong></summary>'+
      '<div class="rp-extra">'+row("ИИС · Фонды · Акции",r.held.map(rub).join(" · "))+row("Сейчас на трёх счетах",rub(r.value)+" · "+ratio(r.value))+
      row("После покупки / цель",rub(r.after)+" / "+rub(r.target))+r.orders.map(o=>row(esc(o.ticker)+" · лимит",num(o.limit,9)+(o.kind==="bond"?"% номинала · НКД "+num(o.nkd,9)+" ₽ за бумагу":" ₽ за бумагу"))).join("")+"</div></details>";
  }
  function render(p){
    if(!p)return "";
    const edit=button("edit","Изменить доли");
    const start='<section class="panel rp space"><div class="rp-line"><h2>План докупки</h2>';
    const pending=p.pending?'<p role="status">'+message("pending")+'</p>':"";
    if(!p.rows)return start+'</div><p role="status">'+message(p.state)+'</p>'+pending+receipts(p.lastOrders)+'</section>';
    const policy=p.role==="stocks"?"На этом счёте покупаем акции.":p.annual==null?"Нет полной истории ИИС за год.":
      "Взносы на ИИС за год · "+rub(p.annual)+". "+(p.role==="iis"?"На ИИС покупаем ОФЗ.":
      p.annual>=400000?"Доступны фонды и ОФЗ.":"На этом счёте пока доступны только фонды.");
    const footer='<p class="note">'+policy+' Общая стратегия · версия '+p.version+'</p>'+receipts(p.lastOrders)+'<div class="rp-actions">'+edit+'</div></section>';
    if(p.state!=="ready")return start+'</div><p role="status">'+message(p.state)+'</p>'+pending+footer;
    const buy=p.rows.filter(r=>r.orders.length);
    const empty=!buy.length?'<p>Подходящих лотов нет. Остаток остаётся на счёте.</p>':"";
    return start+'<small>Сверено '+date(p.asOf)+'</small></div><p role="status">Зачислено на «'+esc(p.name)+'» · <b>'+rub(p.deposit)+'</b>'+(p.date?" · "+date(p.date):"")+'</p>'+
      '<div class="rp-metrics">'+metric("На докупку",p.budget)+metric("Бумаги с НКД",p.cost)+metric("Резерв комиссии · "+pct(p.reserve),p.fee)+metric("Останется",p.left)+'</div>'+
      (Number(p.available)>Number(p.budget)?'<p>Недоступно из остатка взносов · '+rub(p.available-p.budget)+'</p>':"")+
      '<p class="note">Цели по трём счетам · '+rub(p.total)+'. Сначала самые большие недовесы.</p>'+empty+
      (buy.length>1?'<label>Порядок строк <select id="rp-sort"><option value="gap">По недовесу</option>'+(p.orders.some(o=>o.change!=null)?'<option value="day">По снижению за день</option>':'')+'<option value="cost">По сумме покупки</option></select></label>':"")+
      '<div id="rp-buy">'+buy.map(r=>breakdown(r,p)).join("")+'</div><details data-rp-index="outside"><summary>Вне плана</summary>'+p.rows.filter(r=>!r.orders.length).map(r=>row(esc(r.name),message(r.reason))).join("")+'</details>'+
      pending+(buy.length?'<div class="rp-actions">'+button("review","Сверить покупки")+button("buy","Докупить по стратегии",!p.trading)+'</div>':"")+
      (!p.trading&&!p.pending?'<small>Торговля отключена. Доступен только расчёт.</small>':"")+footer;
  }
  function sort(el,p){
    const rows=p.rows.filter(r=>r.orders.length);
    const day=r=>Math.min(...r.orders.filter(o=>o.change!=null).map(o=>Number(o.change)));
    rows.sort((a,b)=>el.value==="day"?day(a)-day(b):b[el.value]-a[el.value]);
    const list=el.closest(".rp").querySelector("#rp-buy");
    for(const r of rows)list.append(list.querySelector('[data-rp-index="'+r.index+'"]'));
  }
  function parse(s){
    const v=s.trim().replace(",",".");
    return /^\d{1,3}(\.\d{1,4})?$/.test(v)&&Number(v)<=100?Math.round(Number(v)*10000):NaN;
  }
  function balance(values,locked){
    const fixed=values.reduce((a,x,i)=>a+(locked.has(i)?x:0),0);
    const free=values.reduce((a,x)=>a+x,0)-fixed;
    if(!free||fixed>1000000||!Number.isFinite(fixed))return null;
    const pairs=[];
    const out=values.map((v,i)=>{
      if(locked.has(i))return v;
      const product=v*(1000000-fixed);
      pairs.push([product%free,i]);
      return Math.floor(product/free);
    });
    const left=1000000-out.reduce((a,x)=>a+x,0);
    for(const [,i] of pairs.sort((a,b)=>b[0]-a[0]).slice(0,left))out[i]++;
    return out;
  }
  function orders(p){
    return p.orders.map(o=>row(esc(o.ticker)+" · "+num(o.lots)+" лот. ("+num(o.quantity)+" шт.)<small>Лимит "+
      num(o.limit,9)+(o.kind==="bond"?"% номинала · НКД "+num(o.nkd,9)+" ₽/шт.":" ₽/шт.")+"</small>",rub(o.amount))).join("")+
      row("Стоимость с НКД",rub(p.cost))+row("Резерв комиссии",rub(p.fee))+row("Остаток с учётом резерва",rub(p.left));
  }
  function editor(el,p,active){
    const entries=p.rows.slice().sort((a,b)=>a.index-b.index);
    const locked=new Set(),stack=[];
    let timer,sequence=0;
    el.innerHTML='<h2 id="dialog-title">Доли общей стратегии</h2><p>Цели для трёх счетов. Изменения пересчитают план на каждом счёте.</p>'+
      '<label>Версия для черновика <select id="rp-ver">'+p.history.map(h=>'<option value="'+h.version+'">'+h.version+' · '+date(h.date)+'</option>').join("")+'</select></label>'+
      '<div class="rp-stick"><div class="rp-line"><b id="rp-total"></b><button id="rp-balance">Распределить остаток</button></div><div id="rp-preview" role="status"></div>'+
      '<div class="rp-actions"><button id="rp-undo">Отменить правку</button><button id="rp-save">Применить ко всем трём счетам</button></div></div>'+
      entries.map((r,i)=>'<label class="rp-entry"><span>'+esc(r.name)+'<small>'+esc(r.tickers.join(" + "))+' · '+(r.kind==="bond"?"ИИС, затем фонды":r.kind==="etf"?"Счёт фондов":"Счёт акций")+'</small><small>Факт '+pct(r.value*100/p.total)+' · Цель '+weight(p.weights[i])+'%</small></span><input aria-label="'+esc(r.name)+', новая доля в процентах" inputmode="decimal" value="'+weight(p.weights[i])+'"><span class="rp-impact"></span></label>').join("");
    const get=s=>el.querySelector(s),inputs=[...el.querySelectorAll("input")],impacts=[...el.querySelectorAll(".rp-impact")];
    const preview=get("#rp-preview"),save=get("#rp-save"),undo=get("#rp-undo"),auto=get("#rp-balance");
    const version=get("#rp-ver");
    let last=inputs.map(x=>x.value),source=String(p.version);
    version.value=source;
    const remember=()=>{stack.push([last,new Set(locked),source]);};
    function assign(list){inputs.forEach((x,i)=>x.value=list[i]);refresh();}
    function refresh(){
      const id=++sequence;
      clearTimeout(timer);
      last=inputs.map(x=>x.value);
      const weights=last.map(parse),delta=1000000-weights.reduce((a,x)=>a+x,0);
      const valid=Number.isFinite(delta);
      save.disabled=true;undo.disabled=!stack.length;auto.disabled=!valid||delta===0||!balance(weights,locked);
      get("#rp-total").textContent=!valid?"Доля от 0 до 100%, до 4 знаков":delta===0?"Итого 100%":(delta>0?"Добавьте ":"Уберите ")+weight(Math.abs(delta))+" п. п.";
      inputs.forEach((input,i)=>{
        const ok=Number.isFinite(weights[i]);
        input.setAttribute("aria-invalid",String(!ok));
        impacts[i].textContent=ok?weight(weights[i]-p.weights[i])+" п. п. · До цели "+rub(Math.max(0,p.total*weights[i]/1000000-entries[i].value)):"Проверьте долю";
      });
      preview.textContent=delta===0?"Пересчитываем…":"Для применения требуется 100%.";
      if(delta!==0)return;
      timer=setTimeout(async()=>{
        if(!active()||id!==sequence)return;
        try{
          const next=await send(p.account,"preview",{version:p.version,weights});
          if(!active()||id!==sequence)return;
          preview.textContent="Бумаги "+rub(p.cost)+" → "+rub(next.cost)+" · Резерв "+rub(next.fee)+" · Остаток "+rub(next.left);
          for(const r of next.rows)impacts[r.index].textContent+=" · "+(r.orders.map(o=>o.ticker+" "+o.lots+" лот.").join(", ")||message(r.reason));
          save.disabled=!weights.some((v,i)=>v!==p.weights[i]);
        }catch(e){if(id===sequence)preview.textContent=e.message;}
      },250);
    }
    inputs.forEach((input,i)=>input.oninput=()=>{remember();locked.add(i);refresh();});
    auto.onclick=()=>{remember();assign(balance(last.map(parse),locked).map(weight));};
    undo.onclick=()=>{const [prev,keys,id]=stack.pop();version.value=source=id;locked.clear();keys.forEach(i=>locked.add(i));assign(prev);};
    version.onchange=e=>{remember();source=version.value;locked.clear();assign(p.history.find(h=>h.version===Number(e.target.value)).weights.map(weight));};
    save.onclick=async()=>{
      el.inert=true;
      try{
        await send(p.account,"save",{version:p.version,weights:last.map(parse)});
        if(active())el.innerHTML='<h2 id="dialog-title">Общая стратегия сохранена</h2><p>Планы обновлены. Заявки не отправлялись.</p>';
      }catch(e){preview.textContent=e.message;}
      finally{el.inert=false;}
    };
    refresh();
  }
  function open(action,p,dialog,refresh){
    if(!p?.rows||dialog.open)return;
    const el=dialog.querySelector("#details"),route=location.hash;
    let alive=true,token=null,timer;
    const active=()=>alive&&dialog.open&&location.hash===route;
    const cancel=t=>send(p.account,"cancel",{token:t}).catch(()=>{});
    dialog.classList.add("rp-dialog");
    dialog.addEventListener("close",()=>{
      alive=false;clearTimeout(timer);dialog.classList.remove("rp-dialog");el.inert=false;
      if(token)cancel(token);
      refresh();
    },{once:true});
    el.innerHTML='<h2 id="dialog-title">Сверяем данные с брокером…</h2>';
    dialog.showModal();
    if(action==="edit"){editor(el,p,active);return;}
    if(action==="review"){
      el.innerHTML='<h2 id="dialog-title">Сверка покупок · '+esc(p.name)+'</h2>'+orders(p)+'<p>Только расчёт. Заявки не отправлены.</p>';return;
    }
    if(action!=="buy"||!p.trading){dialog.close();return;}
    const failed=e=>{if(active())el.innerHTML='<h2 id="dialog-title">Проверьте статус</h2><p>'+esc(e.message)+'</p><p>Не повторяйте покупку до сверки с брокером.</p>';};
    send(p.account,"prepare",{plan:p.id}).then(data=>{
      if(!active()){cancel(data.token);return;}
      token=data.token;
      el.innerHTML='<h2 id="dialog-title">Подтвердить покупку?</h2><p><b>'+esc(data.plan.name)+'</b> · Лимитные заявки до конца торгового дня.</p>'+
        orders(data.plan)+row("С комиссией по оценке брокера",rub(data.estimate))+
        '<p>После подтверждения заявки уходят по очереди. Возможны частичное исполнение и остановка. Уже отправленные заявки останутся у брокера.</p>'+
        '<div class="rp-actions"><button id="rp-no">Нет</button><button id="rp-yes">Да, купить</button></div><small>Подтверждение действует 45 секунд.</small>';
      el.querySelector("#rp-no").onclick=()=>dialog.close();el.querySelector("#rp-no").focus();
      timer=setTimeout(()=>{if(active()&&token){cancel(token);token=null;failed(Error(message("expired")));}},45000);
      el.querySelector("#rp-yes").onclick=async()=>{
        if(!token||!active())return;
        const once=token;token=null;clearTimeout(timer);
        el.innerHTML='<h2 id="dialog-title">Проверяем условия и отправляем заявки…</h2>';
        try{
          const result=await send(p.account,"confirm",{token:once});
          if(active())el.innerHTML='<h2 id="dialog-title">Результат отправки</h2>'+receipts(result.results)+
            '<p>Не отправлено · '+(result.requested-result.results.length)+'. Проверьте исполнение в Т‑Инвестициях.</p>';
        }catch(e){failed(e);}
      };
    }).catch(failed);
  }
  globalThis.financePlan={badge,render,read,open,parse,balance,sort};
})();
