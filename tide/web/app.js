'use strict';
const $ = id => document.getElementById(id);
let windowStart, info, selected, proposal, week=0, seq=0, duration, confirming=false;
const homeDay=()=>{ const values=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:info.timezone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date()).map(p=>[p.type,p.value])); return [values.year,values.month,values.day].join('-'); };
const dateText=(s, opts)=>new Intl.DateTimeFormat(undefined,opts).format(new Date(s));
const fullTime=s=>dateText(s,{dateStyle:'full',timeStyle:'short'});
async function api(url, body){
  const r=await fetch(url,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  const j=await r.json(); if(!r.ok) throw Error(j.error||'request_failed'); return j;
}
async function availability(){
  const n=++seq;
  if(info){
    const base=new Date(homeDay()+'T00:00:00Z'); base.setUTCDate(base.getUTCDate()+week*7);
    windowStart=base.toISOString().slice(0,10);
  }
  const request='/api/availability?days=7'+(windowStart?'&date='+encodeURIComponent(windowStart):'')+(duration?'&duration='+encodeURIComponent(duration):'');
  $('slots').textContent='Finding open times…'; $('prev').disabled=week===0; $('next').disabled=week>=11;
  selected=null; proposal=null; $('chosen').textContent='No time selected'; $('review').disabled=true;
  $('confirmation').hidden=true; $('booking').hidden=false;
  try{
    const data=await api(request); if(n!==seq)return;
    info=data; windowStart=info.start_date; duration=String(info.duration_minutes);
    const durations=info.duration_options||[info.duration_minutes];
    $('duration-setting').hidden=durations.length<2;
    $('duration').replaceChildren(...durations.map(n=>new Option(n+' min',String(n)))); $('duration').value=duration;
    $('dates').textContent='Times shown in '+Intl.DateTimeFormat().resolvedOptions().timeZone.replaceAll('_',' ')+'.';
    $('tool').replaceChildren(...Object.entries(info.meeting_tools).map(([key, label])=>new Option(label,key)));
    $('tool').value=Object.keys(info.meeting_tools).find(k=>k!=='none')||'none';
    $('slots').replaceChildren();
    if(!info.slots.length) $('slots').textContent='No openings this week. Try the next week.';
    const groups=new Map();
    for(const slot of info.slots){
      const day=dateText(slot.start,{dateStyle:'full'});
      if(!groups.has(day)){
        const div=document.createElement('div'), heading=document.createElement('h3'), times=document.createElement('div');
        div.className='day'; times.className='times'; heading.textContent=day; div.append(heading,times); $('slots').append(div);
        groups.set(day,times);
      }
      const button=document.createElement('button'); button.type='button'; button.textContent=dateText(slot.start,{timeStyle:'short'});
      button.setAttribute('aria-pressed','false'); button.setAttribute('aria-label',fullTime(slot.start));
      button.onclick=()=>{
        if(proposal)return;
        $('slots').querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed','false'));
        selected=slot; button.setAttribute('aria-pressed','true'); $('chosen').textContent=fullTime(slot.start);
        $('review').disabled=!info.public_booking;
        if(!info.public_booking)$('status').textContent='Online booking is not enabled by this host.';
      };
      groups.get(day).append(button);
    }
    if(!info.public_booking)$('status').textContent='Online booking is not enabled by this host.';
  }catch(e){if(n===seq)$('slots').textContent='Availability is temporarily unavailable. Try again shortly.';}
}
$('duration').onchange=()=>{if(!confirming){duration=$('duration').value; availability();}};
$('prev').onclick=()=>{week=Math.max(0,week-1); availability();};
$('next').onclick=()=>{week++; availability();};
$('booking').onsubmit=async e=>{
  e.preventDefault(); if(!selected||!info.public_booking)return;
  $('status').textContent=''; $('join').hidden=true; $('review').disabled=true;
  const requestSeq=seq, start=selected.start;
  try{
    const proposed=await api('/api/preview',{start:selected.start,email:$('email').value.trim(),title:$('title').value.trim(),
                       provider:$('tool').value,duration_minutes:Number(duration),window_start:info.start_date,window_days:info.days});
    if(requestSeq!==seq||selected?.start!==start)return;
    proposal=proposed;
    $('booking').hidden=true; $('confirmation').hidden=false; $('confirm').disabled=false;
    $('summary').textContent=proposal.title+' · '+fullTime(proposal.start)+ ' · '+proposal.duration_minutes+' min · '+info.meeting_tools[proposal.provider]+
      ' · '+proposal.email+(proposal.will_invite?' · A calendar invitation will be sent.':' · No calendar invitation will be sent.');
    $('confirm').focus();
  }catch(e){if(requestSeq!==seq||selected?.start!==start)return;$('review').disabled=false;$('status').textContent=e.message==='slot_unavailable'?'That slot is no longer free. Choose another.':'Could not preview that booking.';}
};
$('back').onclick=()=>{proposal=null;$('confirmation').hidden=true;$('booking').hidden=false;$('review').disabled=false;$('title').focus();};
$('confirm').onclick=async ()=>{
  if(!proposal||confirming)return;
  confirming=true; $('duration').disabled=true;
  $('confirm').disabled=true;$('back').disabled=true;$('prev').disabled=true;$('next').disabled=true;
  $('status').textContent='Saving your meeting…';
  try{
    const result=await api('/api/book',{confirmation_token:proposal.confirmation_token});
    $('confirmation').hidden=true;
    if(result.state==='confirmed'){
      $('status').textContent='Booked: '+fullTime(result.start)+'. Reference: '+result.id+'.';
      if(result.join_url){
        const url=new URL(result.join_url);
        if(url.protocol==='https:'){ $('join').href=url.href; $('join').hidden=false; }
      }
    }else{
      $('status').textContent='The booking is not confirmed. Contact the host with reference '+result.id+'. Do not book again yet.';
    }
  }catch(e){
    $('status').textContent=e.message==='slot_unavailable'?'That time is no longer free. Choose another.':
      e.message==='proposal_expired'?'This preview expired. Review the booking again.':'Could not verify the booking. Give the host reference '+proposal.id+'. Do not book again yet.';
  }finally{
    confirming=false;$('duration').disabled=false;
    $('prev').disabled=week===0;$('next').disabled=week>=11;$('back').disabled=false;proposal=null;
  }
};
availability();
