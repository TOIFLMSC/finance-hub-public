"use strict";

globalThis.financeInvestChartDetails = (() => {
  const find = target => target.closest?.("[data-invest-tip],[data-invest-ring]");

  function segment(ring, event) {
    const box=ring.getBoundingClientRect();
    const x=(event.clientX-box.left)/box.width-.5, y=(event.clientY-box.top)/box.height-.5;
    const radius=Math.hypot(x,y);
    if(radius>.5||radius<.31)return "";
    const portion=(Math.atan2(x,-y)/(Math.PI*2)+1)%1*100;
    let slices;
    try { slices=JSON.parse(ring.dataset.investRing); } catch { return ""; }
    return slices.find(([end])=>portion<end)?.[1]||"";
  }

  function show(anchor,content,event) {
    const view=anchor.closest("#view");
    if(!view)return;
    let tip=view.querySelector(".invest-chart-tooltip");
    if(!content){if(tip)tip.hidden=true;return;}
    if(!tip){
      tip=document.createElement("div");
      tip.className="invest-chart-tooltip";
      tip.setAttribute("aria-hidden","true");
      view.append(tip);
    }
    if(tip.textContent!==content)tip.textContent=content;
    tip.hidden=false;
    const rect=anchor.getBoundingClientRect();
    const x=event?.clientX??rect.left, y=event?.clientY??rect.bottom;
    const width=document.documentElement.clientWidth, height=document.documentElement.clientHeight;
    tip.style.left=`${Math.max(8,Math.min(x+12,width-tip.offsetWidth-8))}px`;
    tip.style.top=`${Math.max(8,y+tip.offsetHeight+20<height?y+12:y-tip.offsetHeight-12)}px`;
  }

  function bind(view) {
    function reveal(event) {
      const target=find(event.target);
      if(!target)return;
      if(event.type==="pointermove"&&event.pointerType==="touch")return;
      const point=target.dataset.investTip || (event.type!=="focusin"?segment(target,event):"");
      show(target,point,event);
    }
    for(const type of ["pointermove","click","focusin"])view.addEventListener(type,reveal);
    view.addEventListener("pointerout",event=>{
      const target=find(event.target);
      if(target&&!target.contains(event.relatedTarget))show(target,"");
    });
    view.addEventListener("focusout",event=>{
      const target=find(event.target);
      if(target)show(target,"");
    });
    view.addEventListener("keydown",event=>{if(event.key==="Escape")show(event.target,"");});
  }
  return {bind,show,segment};
})();
