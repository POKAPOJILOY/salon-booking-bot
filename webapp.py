import asyncio
import hashlib
import hmac
import html
import json
import logging
import time
from datetime import date, datetime
from datetime import time as day_time
from datetime import timedelta, timezone
from urllib.parse import parse_qsl

from aiohttp import web

import config
import texts
from client import valid_name, valid_phone
from database import BOOKING_SERVICE_SELECT, LOCAL_TZ, SalonDB, SlotUnavailable, QuoteChanged, local_time, utc_now, client_day_allowed, CLIENT_BOOKING_DAYS
from keyboards import booking_actions
from notifications import notify_master
from views import bookings_for_day, compress_free_slots, free_slots_for_day

MAX_INIT_DATA_AGE = 86400

BOT_KEY = web.AppKey("bot")
DB_KEY = web.AppKey("db")
MASTER_ID_KEY = web.AppKey("master_id")
BOT_TOKEN_KEY = web.AppKey("bot_token")
TG_USER_KEY = web.RequestKey("tg_user")

APP_HTML = """
<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>Запись на маникюр</title>
<style>
:root{color-scheme:light dark;--target:44px;
--bg:#F6F1EA;--card:#FFFDF9;--text:#2C2420;--muted:#6F6157;--accent:#7A2E3F;--accent-ink:#FFFDF9;
--soft:#F1E4DE;--line:rgba(44,36,32,.14);--err:#A63A3A;--ok:#3E7A4E}
@media(prefers-color-scheme:dark){:root{
--bg:#1F1A17;--card:#2B241F;--text:#F0E7DD;--muted:#B4A397;--accent:#D8959F;--accent-ink:#2B161B;
--soft:#3D2C30;--line:rgba(240,231,221,.16);--err:#E2908B;--ok:#9AC8A4}}
*{box-sizing:border-box}
body{margin:0;background:var(--tg-theme-bg-color,var(--bg));color:var(--tg-theme-text-color,var(--text));
font-family:system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.45;-webkit-text-size-adjust:100%}
main{max-width:430px;margin:0 auto;min-height:100vh;
padding:calc(14px + env(safe-area-inset-top,0px)) 16px calc(20px + env(safe-area-inset-bottom,0px))}
h1,h2,.serif{font-family:Georgia,"Times New Roman",serif;font-weight:600}
h1{font-size:23px;line-height:1.25;margin:0}
h2{font-size:19px;line-height:1.3;margin:0 0 4px}
button{font:inherit;cursor:pointer;border:none;background:none;color:inherit}
button:focus-visible,input:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.muted{color:var(--muted)}.small{font-size:13px}
.crumb{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);margin:0 0 4px}
.sub{color:var(--muted);font-size:14px;margin:4px 0 0}
/* шапка */
.masthead{display:flex;align-items:center;gap:12px;margin:0 0 18px}
.masthead img{width:52px;height:52px;border-radius:50%;object-fit:cover;flex:none}
.masthead .t{min-width:0}
/* навигация */
.back{display:inline-flex;align-items:center;gap:6px;min-height:36px;padding:4px 0;margin:0 0 10px;
color:var(--accent);font-weight:600;font-size:14px}
.back svg{flex:none}
/* карточки выбора */
.list{display:grid;gap:10px;margin:14px 0 0}
.opt{display:flex;align-items:center;gap:12px;width:100%;min-height:var(--target);text-align:left;
background:var(--card);border:1.5px solid var(--line);border-radius:16px;padding:13px 14px;
transition:border-color .15s,background .15s}
.opt .grow{flex:1;min-width:0}
.opt .name{font-weight:600;font-size:15px}
.opt .meta{color:var(--muted);font-size:13px;margin:2px 0 0}
.opt .when{font-family:Georgia,serif;font-size:17px;font-weight:600;white-space:nowrap}
.opt .price{font-weight:700;white-space:nowrap;font-size:15px}
.opt .mark{width:22px;height:22px;flex:none;border-radius:50%;border:1.5px solid var(--line);
display:flex;align-items:center;justify-content:center}
.opt .mark svg{display:none}
.opt.on{border-color:var(--accent);background:var(--soft)}
.opt.on .mark{border-color:var(--accent);background:var(--accent)}
.opt.on .mark svg{display:block}
/* календарь и время */
.wd,.cal{display:grid;grid-template-columns:repeat(7,1fr);gap:6px}
.wd{margin:14px 0 4px;text-align:center;font-size:11px;color:var(--muted);letter-spacing:.06em}
.cal .cell{aspect-ratio:1;border-radius:12px;background:var(--card);border:1.5px solid var(--line);
font-size:14px;font-weight:600;transition:background .15s}
.cal .cell:disabled{opacity:.32;background:none;border-color:transparent}
.cal .cell.on{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.cal .off{visibility:hidden}
.tgrid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:14px 0 0}
.tgrid .cell{min-height:var(--target);border-radius:12px;background:var(--card);
border:1.5px solid var(--line);font-size:15px;font-weight:600;font-family:Georgia,serif;transition:background .15s}
.tgrid .cell.on{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
/* кнопки */
.cta-zone{position:sticky;bottom:0;margin:18px -16px calc(-20px - env(safe-area-inset-bottom,0px));
padding:12px 16px calc(12px + env(safe-area-inset-bottom,0px));
background:linear-gradient(transparent,var(--bg) 45%)}
.btn{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;min-height:50px;
border-radius:14px;padding:12px 18px;font-weight:700;font-size:15px;transition:opacity .15s,transform .15s}
.btn:active{transform:scale(.985)}
.btn-primary{background:var(--accent);color:var(--accent-ink)}
.btn-primary:disabled{opacity:.45;transform:none}
.btn-ghost{border:1.5px solid var(--line);color:var(--text);background:var(--card);margin-top:8px}
/* сводка и форма */
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px 16px;margin:14px 0 0}
.card .row{display:flex;justify-content:space-between;gap:12px;padding:5px 0;font-size:14px}
.card .row .k{color:var(--muted)}
.card .row .v{font-weight:600;text-align:right;overflow-wrap:anywhere}
.card .row.total{border-top:1px solid var(--line);margin-top:6px;padding-top:10px}
.card .row.total .v{font-family:Georgia,serif;font-size:17px}
label{display:block;font-size:13px;color:var(--muted);margin:12px 0 4px}
input{width:100%;min-height:var(--target);padding:10px 14px;border:1.5px solid var(--line);border-radius:12px;
background:var(--card);color:inherit;font:inherit;font-size:16px}
input:focus{outline:2px solid var(--accent);outline-offset:0}
.err{color:var(--err);font-size:13px;min-height:18px;margin:8px 0 0}
a.link{color:var(--accent);font-weight:600;text-decoration:underline;text-underline-offset:2px}
/* состояния */
.state{padding:44px 0;text-align:center}
.state .ico{display:inline-flex;width:56px;height:56px;border-radius:50%;align-items:center;justify-content:center;
background:var(--soft);color:var(--accent);margin:0 0 12px}
.state h2{margin:0 0 6px}
.state p{color:var(--muted);font-size:14px;margin:0 auto;max-width:300px}
.spin{display:inline-block;width:20px;height:20px;border-radius:50%;vertical-align:-4px;margin-right:8px;
border:2.5px solid var(--line);border-top-color:var(--accent);animation:rot 1s linear infinite}
@keyframes rot{to{transform:rotate(360deg)}}
.note{font-size:12px;color:var(--muted);text-align:center;margin:14px 0 0}
/* мастер */
.nav{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin:14px 0}
.nav button{min-height:40px;border-radius:12px;background:var(--card);border:1.5px solid var(--line);
font-size:13px;font-weight:600}
.msum{display:grid;gap:2px;background:var(--card);border:1.5px solid var(--line);border-radius:16px;
padding:12px 14px;margin:2px 0 0}
.msumline{font-weight:600;font-size:14px}
.msumrev{font-size:13px;color:var(--muted)}
.msec{margin:18px 0 0}
.msechead{display:flex;align-items:baseline;justify-content:space-between;gap:10px;margin:0 0 8px}
.msechead h3{font-family:Georgia,"Times New Roman",serif;font-size:16px;font-weight:600;margin:0}
.mcount{font-size:12px;color:var(--muted)}
.mlist{display:grid;gap:10px}
.bkcard{display:flex;align-items:center;gap:10px;width:100%;min-width:0;padding:12px;border-radius:16px;
background:var(--card);border:1.5px solid var(--line);border-left:4px solid var(--accent);text-align:left}
.bkcard.past{opacity:.58}
.bkcard.open{background:var(--soft);border-color:var(--accent);border-left-color:var(--accent)}
.bktime{display:flex;flex-direction:column;flex:none;min-width:54px;line-height:1.15}
.bkstart{font-family:Georgia,serif;font-weight:700;font-size:16px;white-space:nowrap}
.bkend{font-size:12px;color:var(--muted);white-space:nowrap;margin-top:2px}
.bkmain{flex:1;min-width:0}
.bkclient{font-weight:600;font-size:15px;overflow-wrap:anywhere}
.bksvc{font-size:13px;color:var(--muted);overflow-wrap:anywhere;margin-top:1px}
.bkmeta{margin-top:5px;display:flex;flex-wrap:wrap;gap:6px}
.bktag{font-size:11px;color:var(--muted);background:var(--bg);border:1px solid var(--line);
border-radius:999px;padding:1px 7px;white-space:nowrap}
.bkside{display:flex;flex-direction:column;align-items:flex-end;gap:3px;flex:none}
.bkprice{font-weight:700;font-size:14px;white-space:nowrap}
.bkstate{font-size:11px;color:var(--muted)}
.bkchev{color:var(--muted);font-size:18px;line-height:1}
.freegrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.freecard{display:flex;flex-direction:column;align-items:flex-start;gap:2px;min-height:54px;padding:9px 12px;
border-radius:14px;background:var(--card);border:1.5px dashed var(--ok);text-align:left;min-width:0}
.freetime{font-family:Georgia,serif;font-weight:700;font-size:15px;white-space:nowrap}
.freehint{font-size:11px;color:var(--muted);line-height:1.25}
.breakcard{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 12px;
border-radius:12px;background:var(--soft);border:1px dashed var(--line);color:var(--muted);font-size:13px}
.breaklabel{font-weight:600}
.breaktime{font-family:Georgia,serif;font-weight:600;white-space:nowrap}
.blockcard{display:flex;align-items:center;gap:10px;width:100%;min-width:0;padding:11px 12px;
border-radius:14px;background:var(--card);border:1.5px solid var(--err);border-left:4px solid var(--err);
text-align:left}
.blockcard.open{background:var(--soft)}
.blockico{flex:none;width:28px;height:28px;border-radius:50%;border:1.5px solid var(--err);color:var(--err);
display:flex;align-items:center;justify-content:center;font-size:13px;font-weight:700}
.blockmain{flex:1;min-width:0}
.blockreason{display:block;font-weight:600;font-size:14px;overflow-wrap:anywhere}
.blockmeta{display:block;font-size:12px;color:var(--muted)}
.blocktime{font-family:Georgia,serif;font-weight:700;font-size:13px;white-space:nowrap;color:var(--err)}
.items{display:grid;gap:8px;margin-top:12px}
.mrow{display:flex;align-items:center;gap:10px;min-height:var(--target);padding:10px 14px;border-radius:14px;
background:var(--card);border:1.5px solid var(--line);font-size:14px;text-align:left;width:100%}
.mrow .t{font-family:Georgia,serif;font-weight:700;white-space:nowrap}
.mrow .grow{flex:1;min-width:0}.mrow .svc{font-size:12px;color:var(--muted)}
.mrow.past{opacity:.55}
.mrow.free{border-style:dashed;color:var(--ok)}
.mrow.blk{border-style:dashed;color:var(--err)}
.mrow.plain{color:var(--muted)}
.nav button.on{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.calbtn{width:100%;min-height:var(--target);border-radius:12px;background:var(--card);border:1.5px solid var(--line);
font-size:14px;font-weight:600;margin:0 0 10px;display:flex;align-items:center;justify-content:center;gap:8px}
.calpop{background:var(--card);border:1.5px solid var(--line);border-radius:16px;padding:10px 10px 12px;margin:0 0 12px}
.calhead{display:flex;align-items:center;justify-content:space-between;margin:0 0 6px;font-weight:600;font-size:14px}
.calhead button{min-width:36px;min-height:36px;border-radius:10px;color:var(--accent);font-size:20px;font-weight:700}
.calpop .cal{gap:4px;margin:0}
.calpop .cell{aspect-ratio:1;border-radius:10px;background:transparent;border:1.5px solid transparent;font-size:13px;font-weight:600}
.calpop .cell.today:not(.on){border-color:var(--accent)}
.calpop .cal .cell.on{background:var(--accent);color:var(--accent-ink);border-color:var(--accent)}
.confirmbar{display:flex;gap:8px;margin:0 0 4px}
.confirmbar .btn{width:auto;min-height:var(--target);padding:9px 16px;font-size:14px}
.danger{background:var(--err);color:#fff}
@media(prefers-reduced-motion:reduce){*{animation-duration:.01ms!important;transition-duration:.01ms!important}}
</style></head><body><main id="app"><p class="muted" style="padding:40px 0;text-align:center"><span class="spin"></span>Загружаем…</p></main>
<script>
const app=document.getElementById('app');
const initData=(new URLSearchParams(location.hash.slice(1))).get('tgWebAppData')||'';
const params=new URLSearchParams(location.search);
const masterMode=location.pathname.indexOf('master')>-1;
const money=n=>new Intl.NumberFormat('ru-RU').format(n)+' ₽';
const MASTER={name:'__MASTER_NAME__',tagline:'__MASTER_TAGLINE__',photo:'__MASTER_PHOTO__',address:'__MASTER_ADDRESS__',mapUrl:'__MASTER_MAP_URL__',contact:'__MASTER_CONTACT__',directions:'__MASTER_DIRECTIONS__'};
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e}
const SVG={
 back:'<svg width="16" height="16" viewBox="0 0 16 16" fill="none"><path d="M10 3L5 8l5 5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
 check:'<svg width="12" height="12" viewBox="0 0 12 12" fill="none"><path d="M2 6.5L5 9.5L10 2.5" stroke="#FFFDF9" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
 ok:'<svg width="30" height="30" viewBox="0 0 30 30" fill="none"><path d="M7 15.5L13 21.5L23 9" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
 cal:'<svg width="30" height="30" viewBox="0 0 30 30" fill="none"><rect x="4" y="6" width="22" height="20" rx="4" stroke="currentColor" stroke-width="2"/><path d="M4 12h22M10 3v5M20 3v5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
 warn:'<svg width="30" height="30" viewBox="0 0 30 30" fill="none"><path d="M15 9v8" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/><circle cx="15" cy="21.5" r="1.6" fill="currentColor"/><path d="M13.2 4.8L3.9 21a2.4 2.4 0 002 3.6h18.2a2.4 2.4 0 002-3.6L16.8 4.8a2.1 2.1 0 00-3.6 0z" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/></svg>'
};
async function api(path,opts){
 opts=opts||{};opts.headers=Object.assign({'X-Telegram-Init-Data':initData},opts.headers||{});
 if(opts.body)opts.headers['Content-Type']='application/json';
 const r=await fetch(path,opts);let data={};try{data=await r.json()}catch(e){}
 if(r.status===401){const err=new Error('Сессия устарела — закройте и откройте приложение заново из Telegram.');err.code='unauthorized';throw err}
 if(!r.ok){const err=new Error(data.error||('Ошибка '+r.status));err.code=data.code||'';throw err}
 return data;
}
function masthead(){
 const wrap=el('div','masthead');
 if(MASTER.photo){const img=document.createElement('img');img.src=MASTER.photo;img.alt='';wrap.appendChild(img)}
 const t=el('div','t');
 t.appendChild(el('h1','',MASTER.name));
 if(MASTER.tagline)t.appendChild(el('p','sub',MASTER.tagline));
 wrap.appendChild(t);
 return wrap;
}
function header(crumb,title,sub,back){
 app.innerHTML='';
 app.appendChild(masthead());
 if(back){const b=el('button','back');b.innerHTML=SVG.back+'Назад';b.onclick=back;app.appendChild(b)}
 if(crumb)app.appendChild(el('p','crumb',crumb));
 app.appendChild(el('h2','',title));
 if(sub)app.appendChild(el('p','sub',sub));
}
function loading(crumb,title,back){
 header(crumb,title,'',back);
 const p=el('p','muted');p.innerHTML='<span class="spin"></span>Загружаем…';app.appendChild(p);
}
function loadError(msg,retry,back){
 app.innerHTML='';app.appendChild(masthead());
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.warn;box.appendChild(ico);
 box.appendChild(el('h2','','Не получилось загрузить'));
 box.appendChild(el('p','',msg));
 app.appendChild(box);
 const b=el('button','btn btn-primary','Повторить');b.onclick=retry;
 const zone=el('div','cta-zone');zone.appendChild(b);
 if(back)zone.appendChild(ghostBtn('Назад',back));
 app.appendChild(zone);
}
function ctaZone(primary,secondary,...more){
 const zone=el('div','cta-zone');
 zone.appendChild(primary);
 if(secondary)zone.appendChild(secondary);
 more.forEach(b=>{if(b)zone.appendChild(b)});
 app.appendChild(zone);
 return primary;
}
function primaryBtn(text,onclick){const b=el('button','btn btn-primary',text);b.onclick=onclick;return b}
function ghostBtn(text,onclick){const b=el('button','btn btn-ghost',text);b.onclick=onclick;return b}
function mark(){const m=el('span','mark');m.innerHTML=SVG.check;return m}

/* ---------- клиент ---------- */
const S={step:'service',invite:params.get('invite'),info:null,services:null,service:null,day:null,dayLabel:null,slot:null,booking:null,busy:false,cancelConfirm:false,cancelError:'',r:null,activeList:[]};
async function startClient(){
 try{
  if(S.invite){
   S.info=await api('/api/invite?token='+encodeURIComponent(S.invite));
   if(S.info.active_booking){S.booking=S.info.active_booking;S.step='already';render();return}
   if(S.info.service_active){
    S.service={id:S.info.service_id,name:S.info.service_name,price:S.info.price,duration_min:S.info.duration_min};
    S.step=S.info.windows.length?'windows':'nowindows';
   }else{
    S.services=(await api('/api/services')).services;
    S.step=S.services.length?'pick':'noservices';
   }
  }else{
   S.services=(await api('/api/services')).services;
   try{const mine=await api('/api/my/active');S.activeList=mine.bookings||[]}catch(e){S.activeList=[]}
   S.step=S.services.length?'service':'noservices';
  }
  render();
 }catch(e){
  if(S.invite&&e.message==='Приглашение недействительно')return renderBadInvite();
  loadError(e.message,startClient);
 }
}
function render(){
 ({service:renderServices,pick:renderPick,date:renderDays,time:renderSlots,confirm:renderConfirm,
   windows:renderWindows,nowindows:renderNoWindows,noservices:renderNoServices,
   success:renderSuccess,already:renderAlready,active_list:renderActiveList,
   m_date:renderMyDates,m_time:renderMyTimes,
   m_confirm:renderMyConfirm,m_done:renderMyDone,cancelled:renderCancelled}[S.step])();
}
function openActiveBooking(b){
 S.booking=b;S.cancelConfirm=false;S.cancelError='';S.step='already';render();
}
function activeManageButton(){
 const list=S.activeList||[];
 if(!list.length)return null;
 if(list.length===1){
  const b=list[0];
  return ghostBtn('📋 Моя запись: '+b.day_label+', '+b.time+(b.time_end?'–'+b.time_end:'')+' — управлять',()=>openActiveBooking(b));
 }
 return ghostBtn('📋 Мои записи ('+list.length+') — управлять',()=>{S.step='active_list';render()});
}
function renderActiveList(){
 const list=S.activeList||[];
 header('Мои записи','Активные записи','Выберите запись, чтобы перенести или отменить её.',()=>{
  if(S.services&&S.services.length){S.step='service';render()}else{startClient()}
 });
 if(!list.length){app.appendChild(el('p','sub','Активных записей нет.'));return}
 const wrap=el('div','list');
 list.forEach(b=>{
  const btn=el('button','opt');
  const grow=el('div','grow');
  grow.appendChild(el('p','name',b.service_name));
  grow.appendChild(el('p','meta',b.day_label+' · '+b.time+(b.time_end?'–'+b.time_end:'')+' · '+b.duration_min+' мин'));
  btn.appendChild(grow);
  btn.appendChild(el('span','price',money(b.price)));
  btn.onclick=()=>openActiveBooking(b);
  wrap.appendChild(btn);
 });
 app.appendChild(wrap);
}
function renderServices(){
 header('Запись','Выберите услугу',MASTER.tagline?null:'Что делаем сегодня?');
 const manage=activeManageButton();
 if(manage){manage.style.margin='0 0 12px';app.appendChild(manage)}
 const list=el('div','list');
 S.services.forEach(s=>{
  const b=el('button','opt'+(S.service&&S.service.id===s.id?' on':''));
  const grow=el('div','grow');
  grow.appendChild(el('p','name',s.name));
  grow.appendChild(el('p','meta',s.duration_min+' минут'));
  b.appendChild(grow);b.appendChild(el('span','price',money(s.price)));b.appendChild(mark());
  b.onclick=()=>{S.service=s;S.day=null;S.slot=null;render()};
  list.appendChild(b);
 });
 app.appendChild(list);
 const cta=primaryBtn('Продолжить',()=>{S.step='date';render()});
 cta.disabled=!S.service;
 ctaZone(cta);
}
function renderPick(){
 header('Возвращение','Записаться снова',
  'Услуги «'+S.info.service_name+'» больше нет в прайсе — выберите актуальную');
 const list=el('div','list');
 S.services.forEach(s=>{
  const b=el('button','opt'+(S.service&&S.service.id===s.id?' on':''));
  const grow=el('div','grow');
  grow.appendChild(el('p','name',s.name));
  grow.appendChild(el('p','meta',s.duration_min+' минут'));
  b.appendChild(grow);b.appendChild(el('span','price',money(s.price)));b.appendChild(mark());
  b.onclick=()=>{S.service=s;render()};
  list.appendChild(b);
 });
 app.appendChild(list);
 const cta=primaryBtn('Продолжить',()=>{S.step='date';render()});
 cta.disabled=!S.service;
 ctaZone(cta);
}
function renderWindows(){
 header('Возвращение','Записаться снова',
  S.service.name+' · '+money(S.service.price)+' · '+S.service.duration_min+' мин — ближайшие свободные окна:');
 const list=el('div','list');
 S.info.windows.forEach(w=>{
  const b=el('button','opt'+(S.slot&&S.slot.start===w.start?' on':''));
  b.appendChild(el('span','when',w.time));
  const grow=el('div','grow');grow.appendChild(el('p','meta',w.label));b.appendChild(grow);
  b.appendChild(mark());
  b.onclick=()=>{S.slot={start:w.start,label:w.label,time:w.time};S.dayLabel=w.label;render()};
  list.appendChild(b);
 });
 app.appendChild(list);
 const cta=primaryBtn('Продолжить',()=>{S.step='confirm';render()});
 cta.disabled=!S.slot;
 ctaZone(cta,ghostBtn('Выбрать другое время',()=>{S.slot=null;S.step='date';render()}));
}
function renderNoWindows(){
 app.innerHTML='';app.appendChild(masthead());
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.cal;box.appendChild(ico);
 box.appendChild(el('h2','','Свободных окон нет'));
 box.appendChild(el('p','','У услуги «'+S.service.name+'» нет свободных окон в ближайшие 14 дней. Можно посмотреть календарь или выбрать другую услугу.'));
 app.appendChild(box);
 ctaZone(
  primaryBtn('Открыть календарь',()=>{S.step='date';render()}),
  ghostBtn('Выбрать другую услугу',async()=>{
   try{S.services=(await api('/api/services')).services;S.service=null;S.step='service';render()}
   catch(e){loadError(e.message,renderNoWindows)}
  }));
}
function renderNoServices(){
 app.innerHTML='';app.appendChild(masthead());
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.cal;box.appendChild(ico);
 box.appendChild(el('h2','','Пока нет доступных услуг'));
 box.appendChild(el('p','','Мастер обновит прайс — загляните позже.'));
 app.appendChild(box);
 const manage=activeManageButton();
 if(manage)ctaZone(manage);
}
function renderBadInvite(){
 app.innerHTML='';app.appendChild(masthead());
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.warn;box.appendChild(ico);
 box.appendChild(el('h2','','Ссылка устарела'));
 box.appendChild(el('p','','Это приглашение больше недействительно. Можно просто записаться заново — это займёт меньше минуты.'));
 app.appendChild(box);
 ctaZone(primaryBtn('Выбрать услугу',async()=>{
  S.invite=null;S.info=null;
  try{S.services=(await api('/api/services')).services;S.step=S.services.length?'service':'noservices';render()}
  catch(e){loadError(e.message,renderBadInvite)}
 }));
}
async function renderDays(){
 const back=S.invite?()=>{S.info.windows.length?(S.step='windows'):(S.step='nowindows');render()}
  :()=>{S.step='service';render()};
 loading('Шаг 2 из 4','Выберите дату',S.service?back:null);
 if(S.service)app.querySelector('h2').after(el('p','sub',S.service.name+' · '+money(S.service.price)));
 try{
  const data=await api('/api/days?service_id='+S.service.id);
  app.innerHTML='';
  app.appendChild(masthead());
  if(S.service){const b=el('button','back');b.innerHTML=SVG.back+'Назад';b.onclick=back;app.appendChild(b)}
  app.appendChild(el('p','crumb','Шаг 2 из 4'));
  app.appendChild(el('h2','','Выберите дату'));
  app.appendChild(el('p','sub',S.service.name+' · '+money(S.service.price)));
  const open={};data.days.forEach(d=>open[d.date]=d.label);
  const wd=el('div','wd');['Пн','Вт','Ср','Чт','Пт','Сб','Вс'].forEach(d=>wd.appendChild(el('span','',d)));
  const cal=el('div','cal');
  const cells=[];
  for(let i=0;i<14;i++){
   const d=new Date(data.today+'T00:00:00');d.setDate(d.getDate()+i);
   const iso=d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
   cells.push({iso:iso,day:d.getDate(),wd:(d.getDay()+6)%7,on:!!open[iso],label:open[iso]});
  }
  for(let i=0;i<cells[0].wd;i++)cal.appendChild(el('span','off'));
  cells.forEach(c=>{
   const b=el('button','cell'+(S.day===c.iso?' on':''),String(c.day));
   if(!c.on){b.disabled=true}else{b.onclick=()=>{S.day=c.iso;S.dayLabel=c.label;S.slot=null;renderDays()}}
   cal.appendChild(b);
  });
  app.appendChild(wd);app.appendChild(cal);
  if(!data.days.length)app.appendChild(el('p','sub','Ближайшие две недели заняты — загляните позже.'));
  const cta=primaryBtn('Продолжить',()=>{S.step='time';render()});
  cta.disabled=!S.day;
  ctaZone(cta);
 }catch(e){loadError(e.message,renderDays)}
}
async function renderSlots(){
 loading('Шаг 3 из 4','Выберите время',()=>{S.step='date';render()});
 try{
  const data=await api('/api/slots?service_id='+S.service.id+'&date='+S.day);
  app.innerHTML='';app.appendChild(masthead());
  const b=el('button','back');b.innerHTML=SVG.back+'Назад';b.onclick=()=>{S.step='date';render()};
  app.appendChild(b);
  app.appendChild(el('p','crumb','Шаг 3 из 4'));
  app.appendChild(el('h2','',data.label));
  app.appendChild(el('p','sub',S.service.name+' · '+money(S.service.price)));
  const grid=el('div','tgrid');
  data.slots.forEach(s=>{
   const c=el('button','cell'+(S.slot&&S.slot.time===s.time?' on':''),s.time);
   c.onclick=()=>{S.slot={start:s.start,time:s.time};S.dayLabel=data.label;renderSlots()};
   grid.appendChild(c);
  });
  app.appendChild(grid);
  if(!data.slots.length)app.appendChild(el('p','sub','На этот день свободного времени уже нет. Выберите другую дату.'));
  const cta=primaryBtn('Продолжить',()=>{S.step='confirm';render()});
  cta.disabled=!S.slot;
  ctaZone(cta);
 }catch(e){loadError(e.message,renderSlots)}
}
function renderConfirm(){
 const back=S.invite&&!S.day?()=>{S.step=S.info.windows.length?'windows':'nowindows';render()}
  :()=>{S.step='time';render()};
 header('Шаг 4 из 4','Проверьте детали','',back);
 const card=el('div','card');
 function row(k,v){const r=el('div','row');r.appendChild(el('span','k',k));r.appendChild(el('span','v',v));card.appendChild(r)}
 row('Услуга',S.service.name);
 row('Дата',S.dayLabel||'');
 if(S.slot&&S.slot.time){
  const parts=S.slot.time.split(':').map(Number), totalMinutes=parts[0]*60+parts[1]+S.service.duration_min;
  const end=String(Math.floor(totalMinutes/60)%24).padStart(2,'0')+':'+String(totalMinutes%60).padStart(2,'0');
  row('Время',S.slot.time+'–'+end);
 }
 row('Длительность',S.service.duration_min+' мин');
 if(MASTER.address)row('Адрес',MASTER.address);
 if(MASTER.directions)row('Как добраться',MASTER.directions);
 const total=el('div','row total');total.appendChild(el('span','k','Стоимость'));
 total.appendChild(el('span','v',money(S.service.price)));card.appendChild(total);
 app.appendChild(card);
 app.appendChild(el('label','','Ваше имя'));
 const name=el('input');name.value=(S.info&&S.info.name)||'';name.autocomplete='name';app.appendChild(name);
 app.appendChild(el('label','','Телефон'));
 const phone=el('input');phone.type='tel';phone.value=(S.info&&S.info.phone)||'';phone.autocomplete='tel';app.appendChild(phone);
 const err=el('p','err','');app.appendChild(err);
 const cta=el('button','btn btn-primary','Подтвердить запись');
 cta.onclick=async()=>{
  err.textContent='';
  if(!name.value.trim()||!phone.value.trim()){err.textContent='Заполните имя и телефон.';return}
  if(S.busy)return;S.busy=true;cta.disabled=true;cta.textContent='Записываем…';
  const body={service_id:S.service.id,invite_token:S.invite||undefined,name:name.value,phone:phone.value,
   quote:[S.service.name,S.service.price,S.service.duration_min]};
  if(S.slot&&S.slot.start){body.start=S.slot.start}else{body.date=S.day;body.time=S.slot.time}
  try{
   const data=await api('/api/booking',{method:'POST',body:JSON.stringify(body)});
   S.booking=data.booking;S.step='success';render();
  }catch(e){
   if(e.code==='quote_changed'){
    S.busy=false;S.service=null;S.slot=null;S.day=null;
    try{await startClient();alertInline('Условия услуги изменились — выберите услугу и время заново.')}
    catch(e2){loadError(e2.message,startClient)}
   }else if(e.code==='slot_taken'){
    S.slot=null;S.busy=false;
    if(S.invite&&!S.day){
     try{S.info=await api('/api/invite?token='+encodeURIComponent(S.invite));S.step=S.info.windows.length?'windows':'nowindows';render()}
     catch(e2){loadError(e2.message,startClient)}
    }else{S.step='time';render();setTimeout(()=>alertInline('Это время только что заняли — выберите другое.'),0)}
   }else if(e.code==='active_booking'){
    try{S.info=await api('/api/invite?token='+encodeURIComponent(S.invite||''))}catch(e2){}
    if(S.info&&S.info.active_booking){S.booking=S.info.active_booking;S.step='already';render()}
    else{err.textContent=e.message;cta.disabled=false;cta.textContent='Подтвердить запись'}
   }else{
    err.textContent=e.message;cta.disabled=false;cta.textContent='Подтвердить запись';
   }
   S.busy=false;
  }
 };
 ctaZone(cta);
 const privacy=el('p','note','Нажимая «Подтвердить запись», вы соглашаетесь на обработку персональных данных. ');
 const pl=el('a','link','Политика конфиденциальности');pl.href='/privacy';pl.target='_blank';pl.rel='noopener';
 privacy.appendChild(pl);app.appendChild(privacy);
 app.appendChild(el('p','note','Имя и телефон можно изменить — они нужны только для связи.'));
 function alertInline(msg){const n=el('p','err',msg);app.insertBefore(n,app.firstChild)}
}
function bookingCard(parent,b){
 const card=el('div','card');
 function row(k,v){const r=el('div','row');r.appendChild(el('span','k',k));r.appendChild(el('span','v',v));card.appendChild(r)}
 row('Услуга',b.service_name);
 row('Дата',b.day_label);
 row('Время',b.time);
 if(b.duration_min!==undefined)row('Длительность',b.duration_min+' мин');
 if(b.price!==undefined)row('Стоимость',money(b.price));
 if(MASTER.address)row('Адрес',MASTER.address);
 if(MASTER.directions)row('Как добраться',MASTER.directions);
 if(MASTER.contact)row('Связь',MASTER.contact);
 if(MASTER.mapUrl){
  const r=el('div','row');r.appendChild(el('span','k','Карта'));
  const v=el('span','v');const a=el('a','link','Открыть карту');a.href=MASTER.mapUrl;a.target='_blank';a.rel='noopener';
  v.appendChild(a);r.appendChild(v);card.appendChild(r);
 }
 parent.appendChild(card);
}
/* Экранирование текста iCalendar (RFC 5545). Слэш/CR/LF — через коды символов,
   чтобы не экранировать их дважды в Python-строке APP_HTML. */
function icsEscape(s){var bs=String.fromCharCode(92);return String(s)
 .replaceAll(bs,bs+bs)
 .replaceAll(';',bs+';')
 .replaceAll(',',bs+',')
 .replaceAll(String.fromCharCode(10),bs+'n')
 .replaceAll(String.fromCharCode(13),'')}
/* Folding по RFC 5545: физические строки ≤75 октетов UTF-8, продолжение —
   с одного пробела. Разрез только между символами (многобайтовый UTF-8 не
   рвётся) и не между обратным слэшем и экранируемым символом: после
   unfolding содержимое совпадает с исходным. */
function foldIcs(line){
 const enc=new TextEncoder();
 if(enc.encode(line).length<=75)return[line];
 const bs=String.fromCharCode(92);
 const out=[];let cur='',curLen=0,limit=75;
 for(const ch of line){
  const n=enc.encode(ch).length;
  if(curLen+n>limit){
   if(cur.endsWith(bs)){cur=cur.slice(0,-1);out.push(cur);cur=bs+ch;curLen=1+n}
   else{out.push(cur);cur=ch;curLen=n}
   limit=74;
  }else{cur+=ch;curLen+=n}
 }
 out.push(cur);
 return out.map((l,i)=>i===0?l:' '+l);
}
/* Одиночное событие из данных записи (ics-поля посчитал сервер): UID общий для
   цепочки переносов, SEQUENCE растёт — календарь обновляет событие. */
function downloadIcs(){
 const b=S.booking;
 if(!b||!b.ics)return;
 const lines=[
  'BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//salon-booking-bot//booking//RU','BEGIN:VEVENT',
  'UID:'+b.ics.uid,
  'DTSTAMP:'+b.ics.dtstamp,
  'SEQUENCE:'+(b.ics.sequence||0),
  'DTSTART:'+b.ics.dtstart,
  'DTEND:'+b.ics.dtend,
  'SUMMARY:'+icsEscape(b.service_name),
  'DESCRIPTION:'+icsEscape('Запись: '+b.service_name+', '+b.duration_min+' мин, '+money(b.price)),
  ...(b.ics.location?['LOCATION:'+icsEscape(b.ics.location)]:[]),
  'END:VEVENT','END:VCALENDAR'
 ];
 const crlf=String.fromCharCode(13,10);
 const body=lines.flatMap(foldIcs).join(crlf)+crlf;
 const blob=new Blob(['﻿'+body],{type:'text/calendar;charset=utf-8'});
 const url=URL.createObjectURL(blob);
 const a=document.createElement('a');
 a.href=url;
 a.download='zapis-'+b.ics.dtstart.slice(0,8)+'.ics';
 document.body.appendChild(a);a.click();a.remove();
 setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function renderSuccess(){
 app.innerHTML='';app.appendChild(masthead());
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.ok;box.appendChild(ico);
 box.appendChild(el('h2','','Вы записаны!'));
 box.appendChild(el('p','','Напомним за 24 часа до визита.'));
 app.appendChild(box);
 bookingCard(app,S.booking);
 app.appendChild(el('p','note','Детали и кнопки переноса — в сообщении от бота.'));
 const cal=ghostBtn('📅 Добавить в календарь',downloadIcs);
 if(window.Telegram&&window.Telegram.WebApp&&window.Telegram.WebApp.close){
  ctaZone(primaryBtn('Готово',()=>window.Telegram.WebApp.close()),cal);
 }else{
  ctaZone(cal);
 }
}
function renderAlready(){
 app.innerHTML='';app.appendChild(masthead());
 if((S.activeList||[]).length>1&&S.booking&&S.booking.id){
  const back=el('button','back');back.textContent='← Мои записи';
  back.onclick=()=>{S.cancelConfirm=false;S.cancelError='';S.step='active_list';render()};
  app.appendChild(back);
 }
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.cal;box.appendChild(ico);
 box.appendChild(el('h2','','У вас уже есть запись'));
 if(!S.booking||!S.booking.id){
  box.appendChild(el('p','','Чтобы перенести или отменить её, используйте кнопки в сообщении от бота.'));
  app.appendChild(box);bookingCard(app,S.booking);return;
 }
 box.appendChild(el('p','','Её можно перенести или отменить прямо здесь.'));
 app.appendChild(box);
 bookingCard(app,S.booking);
 if(S.cancelError)app.appendChild(el('p','err',S.cancelError));
 if(S.cancelConfirm){
  app.appendChild(el('p','err','Отменить запись? Время снова станет доступно другим клиенткам.'));
  const bar=el('div','confirmbar');
  const yes=el('button','btn danger','Да, отменить');yes.onclick=cancelMyBooking;
  const no=el('button','btn btn-ghost','Оставить');no.onclick=()=>{S.cancelConfirm=false;S.cancelError='';render()};
  bar.appendChild(yes);bar.appendChild(no);app.appendChild(bar);
  const zone=el('div','cta-zone');zone.appendChild(ghostBtn('Назад к записи',()=>{S.cancelConfirm=false;render()}));app.appendChild(zone);
  return;
 }
 const resch=ghostBtn('🔄 Перенести запись',startMyReschedule);
 const cancel=ghostBtn('❌ Отменить запись',()=>{S.cancelConfirm=true;S.cancelError='';render()});
 const cal=S.booking.ics?ghostBtn('📅 Добавить в календарь',downloadIcs):null;
 const hasTg=window.Telegram&&window.Telegram.WebApp&&window.Telegram.WebApp.close;
 if(hasTg)ctaZone(primaryBtn('Готово',()=>window.Telegram.WebApp.close()),resch,cancel,cal);
 else{const zone=el('div','cta-zone');zone.appendChild(resch);zone.appendChild(cancel);if(cal)zone.appendChild(cal);app.appendChild(zone)}
}
function startMyReschedule(){
 S.cancelConfirm=false;S.cancelError='';
 S.r={bookingId:S.booking.id,days:null,today:null,day:null,dayLabel:null,slots:null,slot:null,err:'',busy:false};
 S.step='m_date';render();
}
async function renderMyDates(){
 const r=S.r;if(!r)return startClient();
 const back=()=>{S.step='already';render()};
 loading('Перенос записи','Выберите дату',back);
 try{
  const data=await api('/api/my/reschedule?booking_id='+r.bookingId);
  r.today=data.today;r.days=data.days;r.map={};data.days.forEach(d=>r.map[d.date]=d.label);
  renderMyDatesView();
 }catch(e){loadError(e.message,renderMyDates,()=>{S.step='already';render()})}
}
function renderMyDatesView(){
 const r=S.r;if(!r)return startClient();
 const back=()=>{S.step='already';render()};
 app.innerHTML='';app.appendChild(masthead());
 const b=el('button','back');b.innerHTML=SVG.back+'Назад';b.onclick=back;app.appendChild(b);
 app.appendChild(el('p','crumb','Перенос записи'));
 app.appendChild(el('h2','','Выберите дату'));
 app.appendChild(el('p','sub',S.booking.service_name+' · '+money(S.booking.price)+' · '+S.booking.duration_min+' мин'));
 const wd=el('div','wd');['Пн','Вт','Ср','Чт','Пт','Сб','Вс'].forEach(d=>wd.appendChild(el('span','',d)));
 const cal=el('div','cal');
 const cells=[];
 for(let i=0;i<14;i++){
  const d=new Date(r.today+'T00:00:00');d.setDate(d.getDate()+i);
  const iso=d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
  cells.push({iso:iso,day:d.getDate(),wd:(d.getDay()+6)%7,on:!!r.map[iso],label:r.map[iso]});
 }
 for(let i=0;i<cells[0].wd;i++)cal.appendChild(el('span','off'));
 cells.forEach(c=>{
  const btn=el('button','cell'+(r.day===c.iso?' on':''),String(c.day));
  if(!c.on){btn.disabled=true}else{btn.onclick=()=>{r.day=c.iso;r.dayLabel=c.label;r.slot=null;r.slots=null;r.err='';renderMyDatesView()}}
  cal.appendChild(btn);
 });
 app.appendChild(wd);app.appendChild(cal);
 if(!r.days.length)app.appendChild(el('p','sub','Свободных дат для переноса нет — попробуйте позже.'));
 if(r.err)app.appendChild(el('p','err',r.err));
 const cta=primaryBtn('Продолжить',()=>{S.step='m_time';render()});cta.disabled=!r.day;
 ctaZone(cta);
}
async function renderMyTimes(){
 const r=S.r;if(!r||!r.day)return startMyReschedule();
 const back=()=>{r.slot=null;r.err='';S.step='m_date';render()};
 loading('Перенос записи','Выберите время',back);
 try{
  const data=await api('/api/my/reschedule/slots?booking_id='+r.bookingId+'&date='+r.day);
  r.slots=data.slots;r.dayLabel=data.label;
  renderMyTimesView();
 }catch(e){loadError(e.message,renderMyTimes,()=>{S.step='m_date';render()})}
}
function renderMyTimesView(){
 const r=S.r;if(!r||!r.day)return startMyReschedule();
 const back=()=>{r.slot=null;r.err='';S.step='m_date';render()};
 app.innerHTML='';app.appendChild(masthead());
 const b=el('button','back');b.innerHTML=SVG.back+'Назад';b.onclick=back;app.appendChild(b);
 app.appendChild(el('p','crumb','Перенос записи'));
 app.appendChild(el('h2','',r.dayLabel||'Выберите время'));
 app.appendChild(el('p','sub',S.booking.service_name+' · '+money(S.booking.price)+' · '+S.booking.duration_min+' мин'));
 if(r.err)app.appendChild(el('p','err',r.err));
 const grid=el('div','tgrid');
 (r.slots||[]).forEach(s=>{
  const c=el('button','cell'+(r.slot&&r.slot.time===s.time?' on':''),s.time);
  c.onclick=()=>{r.slot={start:s.start,time:s.time};r.err='';renderMyTimesView()};
  grid.appendChild(c);
 });
 app.appendChild(grid);
 if(!(r.slots||[]).length)app.appendChild(el('p','sub','На этот день свободного времени уже нет. Выберите другую дату.'));
 const cta=primaryBtn('Продолжить',()=>{S.step='m_confirm';render()});cta.disabled=!r.slot;
 ctaZone(cta);
}
function renderMyConfirm(){
 const r=S.r;if(!r||!r.slot)return startMyReschedule();
 header('Перенос записи','Подтвердите перенос','',()=>{S.step='m_time';render()});
 const card=el('div','card');
 function row(k,v){const d=el('div','row');d.appendChild(el('span','k',k));d.appendChild(el('span','v',v));card.appendChild(d)}
 row('Услуга',S.booking.service_name);
 row('Было',S.booking.day_label+', '+S.booking.time);
 row('Станет',r.dayLabel+', '+r.slot.time);
 const total=el('div','row total');total.appendChild(el('span','k','Стоимость'));
 total.appendChild(el('span','v',money(S.booking.price)));card.appendChild(total);
 app.appendChild(card);
 const err=el('p','err','');app.appendChild(err);
 const cta=el('button','btn btn-primary','Подтвердить перенос');
 cta.onclick=async()=>{
  if(r.busy)return;r.busy=true;cta.disabled=true;cta.textContent='Переносим…';err.textContent='';
  try{
   const oldId=r.bookingId;
   const data=await api('/api/my/reschedule',{method:'POST',body:JSON.stringify({booking_id:r.bookingId,start:r.slot.start})});
   const idx=(S.activeList||[]).findIndex(x=>x.id===oldId);
   if(idx>=0)S.activeList[idx]=data.booking;else if(S.activeList)S.activeList.push(data.booking);
   S.booking=data.booking;S.r=null;S.cancelConfirm=false;S.cancelError='';S.step='m_done';render();
  }catch(e){
   r.busy=false;
   if(e.code==='slot_taken'){r.slot=null;r.slots=null;r.err=e.message;r.busy=false;S.step='m_time';render()}
   else if(e.message.indexOf('не найдена')>=0){S.r=null;S.booking=null;S.activeList=[];startClient()}
   else{err.textContent=e.message;cta.disabled=false;cta.textContent='Подтвердить перенос'}
  }
 };
 ctaZone(cta);
}
function renderMyDone(){
 app.innerHTML='';app.appendChild(masthead());
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.ok;box.appendChild(ico);
 box.appendChild(el('h2','','Запись перенесена'));
 box.appendChild(el('p','','Мы напомним о визите заранее.'));
 app.appendChild(box);
 bookingCard(app,S.booking);
 app.appendChild(el('p','note','Если вы добавляли запись в календарь, скачайте файл заново — событие обновится.'));
 const cal=ghostBtn('📅 Обновить в календаре',downloadIcs);
 const hasTg=window.Telegram&&window.Telegram.WebApp&&window.Telegram.WebApp.close;
 if(hasTg)ctaZone(primaryBtn('Готово',()=>window.Telegram.WebApp.close()),cal);
 else ctaZone(primaryBtn('Готово',()=>{S.step='already';render()}),cal);
}
function renderCancelled(){
 app.innerHTML='';app.appendChild(masthead());
 const box=el('div','state');
 const ico=el('span','ico');ico.innerHTML=SVG.cal;box.appendChild(ico);
 box.appendChild(el('h2','','Запись отменена'));
 box.appendChild(el('p','','Время снова свободно. Можно записаться заново в любой момент.'));
 app.appendChild(box);
 ctaZone(primaryBtn('Записаться снова',()=>{
  S.invite=null;S.info=null;S.booking=null;S.service=null;S.day=null;S.slot=null;S.r=null;S.step='service';startClient();
 }));
}
async function cancelMyBooking(){
 if(!S.booking||!S.booking.id)return;
 const cancelledId=S.booking.id;
 try{
  await api('/api/my/cancel',{method:'POST',body:JSON.stringify({booking_id:cancelledId})});
  S.activeList=(S.activeList||[]).filter(x=>x.id!==cancelledId);
  S.booking=null;S.cancelConfirm=false;S.cancelError='';S.step='cancelled';render();
 }catch(e){S.cancelConfirm=false;S.cancelError=e.message;render()}
}

/* ---------- мастер ---------- */
const M={date:params.get('date'),data:null,selected:null,confirmCancel:null,sheet:null,services:null,busy:false,warn:null,cal:null};
const MONTHS_RU=['Январь','Февраль','Март','Апрель','Май','Июнь','Июль','Август','Сентябрь','Октябрь','Ноябрь','Декабрь'];
function isoDay(y,m,day){return y+'-'+String(m+1).padStart(2,'0')+'-'+String(day).padStart(2,'0')}
function masterCalendar(){
 const c=M.cal,wrap=el('div','calpop');
 const head=el('div','calhead');
 const prev=el('button','','‹');prev.setAttribute('aria-label','Предыдущий месяц');
 prev.onclick=()=>{c.m--;if(c.m<0){c.m=11;c.y--}renderMaster()};
 const next=el('button','','›');next.setAttribute('aria-label','Следующий месяц');
 next.onclick=()=>{c.m++;if(c.m>11){c.m=0;c.y++}renderMaster()};
 head.appendChild(prev);head.appendChild(el('span','',MONTHS_RU[c.m]+' '+c.y));head.appendChild(next);wrap.appendChild(head);
 const wd=el('div','wd');['Пн','Вт','Ср','Чт','Пт','Сб','Вс'].forEach(x=>wd.appendChild(el('span','',x)));wrap.appendChild(wd);
 const grid=el('div','cal');
 const first=new Date(c.y,c.m,1),offset=(first.getDay()+6)%7,days=new Date(c.y,c.m+1,0).getDate();
 for(let i=0;i<offset;i++)grid.appendChild(el('span','off'));
 for(let day=1;day<=days;day++){
  const iso=isoDay(c.y,c.m,day);
  const btn=el('button','cell'+(iso===M.data.date?' on':'')+(iso===M.data.today?' today':''),String(day));
  btn.onclick=()=>{M.cal=null;M.date=iso;loadDay()};
  grid.appendChild(btn);
 }
 wrap.appendChild(grid);
 return wrap;
}
async function loadDay(){
 try{
  M.data=await api('/api/day'+(M.date?'?date='+M.date:''));
  M.date=M.data.date;M.selected=null;M.confirmCancel=null;M.sheet=null;M.warn=null;M.cal=null;renderMaster();
 }catch(e){loadError(e.message,loadDay)}
}
function msection(title,count){
 const sec=el('section','msec');
 const head=el('div','msechead');
 head.appendChild(el('h3','',title));
 if(count!==undefined)head.appendChild(el('span','mcount',String(count)));
 sec.appendChild(head);
 return sec;
}
function renderMaster(){
 const d=M.data;
 app.innerHTML='';app.appendChild(masthead());
 app.appendChild(el('p','crumb','Рабочий день'));
 app.appendChild(el('h2','',d.title));
 if(M.warn)app.appendChild(el('p','err',M.warn));
 const nav=el('div','nav');
 const prev=el('button','','← Вчера');prev.onclick=()=>{M.date=d.prev;loadDay()};
 const today=el('button','','Сегодня');today.onclick=()=>{M.date=null;loadDay()};
 const next=el('button','','Завтра →');next.onclick=()=>{M.date=d.next;loadDay()};
 nav.appendChild(prev);nav.appendChild(today);nav.appendChild(next);app.appendChild(nav);
 const pick=el('button','calbtn','📅 Выбрать дату');
 pick.setAttribute('aria-expanded',M.cal?'true':'false');
 pick.onclick=()=>{
  if(M.cal){M.cal=null}else{const cur=new Date((M.data.date||M.date||new Date().toISOString().slice(0,10))+'T00:00:00');M.cal={y:cur.getFullYear(),m:cur.getMonth()}}
  renderMaster();
 };
 app.appendChild(pick);
 if(M.cal)app.appendChild(masterCalendar());
 if(d.closed){
  app.style.paddingBottom='';
  const box=el('div','state');const ico=el('span','ico');ico.innerHTML=SVG.cal;box.appendChild(ico);
  box.appendChild(el('h2','','Выходной день'));app.appendChild(box);return;
 }
 const sum=el('div','msum');
 sum.appendChild(el('div','msumline',d.summary));
 sum.appendChild(el('div','msumrev',d.revenue));
 app.appendChild(sum);
 const bookings=d.items.filter(item=>item.type==='booking');
 const frees=d.items.filter(item=>item.type==='free');
 const breaks=d.items.filter(item=>item.type==='break');
 const blocks=d.items.filter(item=>item.type==='block');
 if(bookings.length){
  const sec=msection('Записи',bookings.length);
  const list=el('div','mlist');
  bookings.forEach(item=>{
   const open=M.selected==='b'+item.id;
   const b=el('button','bkcard'+(item.past?' past':'')+(open?' open':''));
   const time=el('div','bktime');
   time.appendChild(el('span','bkstart',item.start));
   time.appendChild(el('span','bkend','до '+item.end));
   b.appendChild(time);
   const main=el('div','bkmain');
   main.appendChild(el('div','bkclient',item.client));
   main.appendChild(el('div','bksvc',item.service));
   const meta=el('div','bkmeta');
   meta.appendChild(el('span','bktag',item.duration_min+' мин'));
   main.appendChild(meta);
   b.appendChild(main);
   const side=el('div','bkside');
   side.appendChild(el('span','bkprice',item.price));
   side.appendChild(el('span',item.past?'bkstate':'bkchev',item.past?'прошла':'›'));
   b.appendChild(side);
   b.onclick=()=>{M.sheet=null;M.confirmCancel=null;M.selected=M.selected==='b'+item.id?null:'b'+item.id;renderMaster()};
   list.appendChild(b);
   if(open)list.appendChild(bookingDetail(item));
  });
  sec.appendChild(list);app.appendChild(sec);
 }
 if(frees.length){
  const sec=msection('Свободные окна',frees.length);
  const grid=el('div','freegrid');
  frees.forEach(item=>{
   const b=el('button','freecard');
   b.appendChild(el('span','freetime',item.start+'–'+item.end));
   b.appendChild(el('span','freehint','Записать или заблокировать'));
   b.onclick=()=>{openSheet(item)};
   grid.appendChild(b);
  });
  sec.appendChild(grid);app.appendChild(sec);
 }
 if(breaks.length){
  const sec=msection('Перерыв');
  const list=el('div','mlist');
  breaks.forEach(item=>{
   const row=el('div','breakcard');
   row.appendChild(el('span','breaklabel','Перерыв'));
   row.appendChild(el('span','breaktime',item.start+'–'+item.end));
   list.appendChild(row);
  });
  sec.appendChild(list);app.appendChild(sec);
 }
 if(blocks.length){
  const sec=msection('Блокировки',blocks.length);
  const list=el('div','mlist');
  blocks.forEach(item=>{
   const open=M.selected==='x'+item.id;
   const b=el('button','blockcard'+(open?' open':''));
   b.appendChild(el('span','blockico','!'));
   const main=el('div','blockmain');
   main.appendChild(el('span','blockreason',item.reason));
   main.appendChild(el('span','blockmeta','Ручная блокировка'));
   b.appendChild(main);
   b.appendChild(el('span','blocktime',item.start+'–'+item.end));
   b.onclick=()=>{M.sheet=null;M.confirmCancel=null;M.selected=M.selected==='x'+item.id?null:'x'+item.id;renderMaster()};
   list.appendChild(b);
   if(open){
    const bar=el('div','confirmbar');
    const yes=el('button','btn danger','Удалить блок');
    yes.onclick=()=>unblock(item.id);
    const no=el('button','btn btn-ghost','Оставить');
    no.onclick=()=>{M.selected=null;renderMaster()};
    bar.appendChild(yes);bar.appendChild(no);list.appendChild(bar);
   }
  });
  sec.appendChild(list);app.appendChild(sec);
 }
 if(!d.items.length)app.appendChild(el('p','sub','Записей нет — день свободен.'));
 if(M.sheet)app.appendChild(sheetCard());
 // При открытой форме глобальную кнопку скрываем: иначе sticky-зона перекрывает
 // карточку формы и появляются две конкурирующие primary-кнопки. Запас снизу
 // (с учётом safe-area) позволяет прокрутить последний элемент выше sticky-зоны.
 app.style.paddingBottom=M.sheet?'0':'calc(88px + env(safe-area-inset-bottom,0px))';
 if(!M.sheet){
  const zone=el('div','cta-zone');
  zone.appendChild(ghostBtn('Заблокировать время',()=>openSheet(null)));
  app.appendChild(zone);
 }
}
function bookingDetail(item){
 const card=el('div','card');
 function row(k,v){const r=el('div','row');r.appendChild(el('span','k',k));r.appendChild(el('span','v',v));card.appendChild(r)}
 row('Клиент',item.client);
 row('Телефон',item.phone);
 row('Услуга',item.service+' · '+item.duration_min+' мин');
 row('Время',M.data.title+', '+item.start+'–'+item.end);
 const total=el('div','row total');total.appendChild(el('span','k','Цена'));
 total.appendChild(el('span','v',item.price));card.appendChild(total);
 if(M.confirmCancel===item.id){
  card.appendChild(el('p','err','Отменить запись: '+item.client+', '+M.data.title+', '+item.start+'?'));
  const bar=el('div','confirmbar');
  const yes=el('button','btn danger','Да, отменить');
  yes.onclick=()=>cancelBooking(item.id);
  const no=el('button','btn btn-ghost','Оставить');
  no.onclick=()=>{M.confirmCancel=null;renderMaster()};
  bar.appendChild(yes);bar.appendChild(no);card.appendChild(bar);
 }else{
  const move=el('button','btn btn-ghost','🔄 Перенести запись');
  move.style.marginTop='10px';
  move.onclick=()=>startMasterReschedule(item);
  card.appendChild(move);
  const btn=el('button','btn btn-ghost','Отменить запись');
  btn.style.marginTop='8px';
  btn.onclick=()=>{M.confirmCancel=item.id;renderMaster()};
  card.appendChild(btn);
 }
 return card;
}
function openSheet(win){
 M.selected=null;M.confirmCancel=null;
 M.sheet={win:win,mode:'book',serviceId:null,time:null,slots:null,err:'',
  start:win?win.start:'',end:win?win.end:'',reason:'',name:'',phone:''};
 renderMaster();
 if(!M.services)loadSheetServices();
}
async function loadSheetServices(){
 try{M.services=(await api('/api/services')).services}
 catch(e){M.services=[]}
 if(M.sheet)renderMaster();
}
async function loadSheetSlots(serviceId){
 const sh=M.sheet;if(!sh)return;
 sh.slots=null;sh.time=null;
 try{
  const data=await api('/api/slots?service_id='+serviceId+'&date='+M.date);
  sh.slots=sh.win?data.slots.filter(s=>s.time>=sh.win.start&&s.time<sh.win.end):data.slots;
 }catch(e){sh.slots=[]}
 if(M.sheet===sh)renderMaster();
}
function sheetCard(){
 const sh=M.sheet;
 const card=el('div','card sheet');
 card.appendChild(el('p','crumb',sh.win?('Окно '+sh.win.start+'–'+sh.win.end+' · '+M.data.title):'Блокировка · '+M.data.title));
 const tabs=el('div','nav');tabs.style.gridTemplateColumns='1fr 1fr';tabs.style.margin='6px 0 4px';
 const tb=el('button',sh.mode==='book'?'on':'','Записать клиента');
 tb.onclick=()=>{sh.mode='book';sh.err='';renderMaster()};
 const tl=el('button',sh.mode==='block'?'on':'','Заблокировать');
 tl.onclick=()=>{sh.mode='block';sh.err='';renderMaster()};
 tabs.appendChild(tb);tabs.appendChild(tl);card.appendChild(tabs);
 if(sh.mode==='book')buildBookForm(card,sh);else buildBlockForm(card,sh);
 const close=el('button','btn btn-ghost','Скрыть');
 close.style.marginTop='8px';
 close.onclick=()=>{M.sheet=null;renderMaster()};
 card.appendChild(close);
 return card;
}
function buildBookForm(card,sh){
 if(!M.services){const p=el('p','muted');p.innerHTML='<span class="spin"></span>Загружаем…';card.appendChild(p);return}
 if(!M.services.length){card.appendChild(el('p','sub','Нет активных услуг — добавьте их в меню бота.'));return}
 const list=el('div','list');list.style.margin='8px 0 0';
 M.services.forEach(s=>{
  const b=el('button','opt'+(sh.serviceId===s.id?' on':''));
  const grow=el('div','grow');
  grow.appendChild(el('p','name',s.name));
  grow.appendChild(el('p','meta',s.duration_min+' минут'));
  b.appendChild(grow);b.appendChild(el('span','price',money(s.price)));b.appendChild(mark());
  b.onclick=()=>{sh.serviceId=s.id;sh.err='';renderMaster();loadSheetSlots(s.id)};
  list.appendChild(b);
 });
 card.appendChild(list);
 if(sh.serviceId){
  if(!sh.slots){const p=el('p','muted');p.innerHTML='<span class="spin"></span>Загружаем…';card.appendChild(p)}
  else if(!sh.slots.length){card.appendChild(el('p','sub','В этом окне не осталось времени для выбранной услуги.'))}
  else{
   const grid=el('div','tgrid');
   sh.slots.forEach(s=>{
    const c=el('button','cell'+(sh.time===s.time?' on':''),s.time);
    c.onclick=()=>{sh.time=s.time;renderMaster()};
    grid.appendChild(c);
   });
   card.appendChild(grid);
  }
 }
 card.appendChild(el('label','','Имя клиента'));
 const name=el('input');name.value=sh.name||'';name.autocomplete='off';
 name.oninput=()=>{sh.name=name.value};
 card.appendChild(name);
 card.appendChild(el('label','','Телефон'));
 const phone=el('input');phone.type='tel';phone.value=sh.phone||'';phone.autocomplete='off';
 phone.oninput=()=>{sh.phone=phone.value};
 card.appendChild(phone);
 card.appendChild(el('p','err',sh.err||''));
 const cta=el('button','btn btn-primary','Подтвердить запись');
 cta.style.marginTop='10px';
 cta.disabled=!(sh.serviceId&&sh.time);
 cta.onclick=()=>submitMasterBooking(name.value,phone.value);
 card.appendChild(cta);
}
function buildBlockForm(card,sh){
 card.appendChild(el('label','','Начало'));
 const start=el('input');start.type='time';start.value=sh.start;
 start.oninput=()=>{sh.start=start.value};card.appendChild(start);
 card.appendChild(el('label','','Конец'));
 const end=el('input');end.type='time';end.value=sh.end;
 end.oninput=()=>{sh.end=end.value};card.appendChild(end);
 card.appendChild(el('label','','Причина (необязательно)'));
 const reason=el('input');reason.value=sh.reason||'';
 reason.oninput=()=>{sh.reason=reason.value};card.appendChild(reason);
 card.appendChild(el('p','err',sh.err||''));
 const cta=el('button','btn btn-primary','Заблокировать');
 cta.style.marginTop='10px';
 cta.onclick=()=>submitBlock(start.value,end.value,reason.value);
 card.appendChild(cta);
}
async function submitMasterBooking(name,phone){
 const sh=M.sheet;if(!sh||M.busy)return;
 sh.name=name;sh.phone=phone;
 if(!name.trim()||!phone.trim()){sh.err='Заполните имя и телефон.';renderMaster();return}
 M.busy=true;
 try{
  await api('/api/day/booking',{method:'POST',body:JSON.stringify({
   service_id:sh.serviceId,date:M.date,time:sh.time,name:name,phone:phone})});
  M.busy=false;M.sheet=null;await loadDay();
 }catch(e){
  M.busy=false;sh.err=e.message;
  if(e.code==='slot_taken'){renderMaster();loadSheetSlots(sh.serviceId)}
  else renderMaster();
 }
}
async function submitBlock(start,end,reason){
 const sh=M.sheet;if(!sh||M.busy)return;
 sh.start=start;sh.end=end;sh.reason=reason;
 if(!start||!end){sh.err='Укажите начало и конец.';renderMaster();return}
 M.busy=true;
 try{
  await api('/api/day/block',{method:'POST',body:JSON.stringify({date:M.date,start:start,end:end,reason:reason})});
  M.busy=false;M.sheet=null;await loadDay();
 }catch(e){M.busy=false;sh.err=e.message;renderMaster()}
}
async function unblock(id){
 try{await api('/api/day/unblock',{method:'POST',body:JSON.stringify({block_id:id})});await loadDay()}
 catch(e){const msg=e.message;await loadDay();M.warn=msg;renderMaster()}
}
async function cancelBooking(id){
 try{
  const data=await api('/api/day/cancel',{method:'POST',body:JSON.stringify({booking_id:id})});
  await loadDay();
  if(data.notification_failed){M.warn='Запись отменена, но клиент не уведомлён — свяжитесь с ним вручную.';renderMaster()}
 }catch(e){const msg=e.message;await loadDay();M.warn=msg;renderMaster()}
}

/* ---------- мастер: перенос записи ---------- */
function startMasterReschedule(item){
 M.selected=null;M.sheet=null;M.confirmCancel=null;
 M.mr={bookingId:item.id,item:item,today:null,days:null,map:{},day:null,dayLabel:null,slots:null,slot:null,err:'',busy:false};
 loadMasterRescheduleDates();
}
async function loadMasterRescheduleDates(){
 const r=M.mr;if(!r)return loadDay();
 try{
  const data=await api('/api/day/reschedule?booking_id='+r.bookingId);
  r.today=data.today;r.days=data.days;r.map={};data.days.forEach(d=>r.map[d.date]=d.label);
  renderMasterRescheduleDates();
 }catch(e){loadError(e.message,loadMasterRescheduleDates,()=>{M.mr=null;loadDay()})}
}
function renderMasterRescheduleDates(){
 const r=M.mr;if(!r)return loadDay();
 app.innerHTML='';app.appendChild(masthead());
 const back=el('button','back');back.innerHTML=SVG.back+'К дню';back.onclick=()=>{M.mr=null;loadDay()};app.appendChild(back);
 app.appendChild(el('p','crumb','Перенос записи'));
 app.appendChild(el('h2','','Выберите дату'));
 app.appendChild(el('p','sub',r.item.client+' · '+r.item.service+' · '+r.item.duration_min+' мин'));
 const wd=el('div','wd');['Пн','Вт','Ср','Чт','Пт','Сб','Вс'].forEach(d=>wd.appendChild(el('span','',d)));
 const cal=el('div','cal');
 const cells=[];
 for(let i=0;i<14;i++){
  const d=new Date(r.today+'T00:00:00');d.setDate(d.getDate()+i);
  const iso=d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
  cells.push({iso:iso,day:d.getDate(),wd:(d.getDay()+6)%7,on:!!r.map[iso]});
 }
 for(let i=0;i<cells[0].wd;i++)cal.appendChild(el('span','off'));
 cells.forEach(c=>{
  const btn=el('button','cell'+(r.day===c.iso?' on':''),String(c.day));
  if(!c.on){btn.disabled=true}else{btn.onclick=()=>{r.day=c.iso;r.dayLabel=r.map[c.iso];r.slot=null;r.slots=null;r.err='';renderMasterRescheduleDates()}}
  cal.appendChild(btn);
 });
 app.appendChild(wd);app.appendChild(cal);
 if(!r.days.length)app.appendChild(el('p','sub','Свободных дат для переноса нет.'));
 if(r.err)app.appendChild(el('p','err',r.err));
 const cta=primaryBtn('Продолжить',()=>{r.err='';loadMasterRescheduleSlots()});cta.disabled=!r.day;
 ctaZone(cta);
 app.style.paddingBottom='calc(88px + env(safe-area-inset-bottom,0px))';
}
async function loadMasterRescheduleSlots(){
 const r=M.mr;if(!r||!r.day){renderMasterRescheduleDates();return}
 try{
  const data=await api('/api/day/reschedule/slots?booking_id='+r.bookingId+'&date='+r.day);
  r.slots=data.slots;r.dayLabel=data.label;renderMasterRescheduleSlots();
 }catch(e){loadError(e.message,loadMasterRescheduleSlots,()=>renderMasterRescheduleDates())}
}
function renderMasterRescheduleSlots(){
 const r=M.mr;if(!r)return loadDay();
 app.innerHTML='';app.appendChild(masthead());
 const back=el('button','back');back.innerHTML=SVG.back+'Назад';back.onclick=()=>{r.err='';r.slot=null;renderMasterRescheduleDates()};app.appendChild(back);
 app.appendChild(el('p','crumb','Перенос записи'));
 app.appendChild(el('h2','',r.dayLabel||'Выберите время'));
 app.appendChild(el('p','sub',r.item.client+' · '+r.item.service+' · '+r.item.duration_min+' мин'));
 if(r.err)app.appendChild(el('p','err',r.err));
 const grid=el('div','tgrid');
 (r.slots||[]).forEach(s=>{
  const c=el('button','cell'+(r.slot&&r.slot.time===s.time?' on':''),s.time);
  c.onclick=()=>{r.slot={start:s.start,time:s.time};r.err='';renderMasterRescheduleSlots()};
  grid.appendChild(c);
 });
 app.appendChild(grid);
 if(!(r.slots||[]).length)app.appendChild(el('p','sub','На этот день свободного времени нет. Выберите другую дату.'));
 const cta=primaryBtn('Продолжить',()=>{if(r.slot)renderMasterRescheduleConfirm()});cta.disabled=!r.slot;
 ctaZone(cta);
 app.style.paddingBottom='calc(88px + env(safe-area-inset-bottom,0px))';
}
function renderMasterRescheduleConfirm(){
 const r=M.mr;if(!r||!r.slot)return loadMasterRescheduleSlots();
 app.innerHTML='';app.appendChild(masthead());
 const back=el('button','back');back.innerHTML=SVG.back+'Назад';back.onclick=()=>renderMasterRescheduleSlots();app.appendChild(back);
 app.appendChild(el('p','crumb','Перенос записи'));
 app.appendChild(el('h2','','Подтвердите перенос'));
 const card=el('div','card');
 function row(k,v){const d=el('div','row');d.appendChild(el('span','k',k));d.appendChild(el('span','v',v));card.appendChild(d)}
 row('Клиент',r.item.client);
 row('Услуга',r.item.service+' · '+r.item.duration_min+' мин');
 row('Было',M.data.title+', '+r.item.start+'–'+r.item.end);
 row('Станет',r.dayLabel+', '+r.slot.time);
 card.appendChild(el('p','note','Клиент получит подтверждение переноса в чате с ботом.'));
 app.appendChild(card);
 const err=el('p','err','');app.appendChild(err);
 const cta=el('button','btn btn-primary','Подтвердить перенос');
 cta.onclick=async()=>{
  if(r.busy)return;r.busy=true;cta.disabled=true;cta.textContent='Переносим…';err.textContent='';
  try{
   const data=await api('/api/day/reschedule',{method:'POST',body:JSON.stringify({booking_id:r.bookingId,start:r.slot.start})});
   const failed=data.notification_failed;M.mr=null;await loadDay();
   if(failed){M.warn='Запись перенесена, но клиент не уведомлён — свяжитесь с ним вручную.';renderMaster()}
  }catch(e){
   r.busy=false;cta.disabled=false;cta.textContent='Подтвердить перенос';
   if(e.code==='slot_taken'){r.slot=null;r.slots=null;r.err=e.message;loadMasterRescheduleSlots()}
   else if(e.message.indexOf('не найдена')>=0){M.mr=null;await loadDay();M.warn=e.message;renderMaster()}
   else{err.textContent=e.message}
  }
 };
 ctaZone(cta);
 app.style.paddingBottom='calc(88px + env(safe-area-inset-bottom,0px))';
}

if(masterMode){loadDay()}else{startClient()}
</script></body></html>"""


def validate_init_data(init_data: str, bot_token: str, max_age: int = MAX_INIT_DATA_AGE) -> dict | None:
    if not init_data or not bot_token:
        return None
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None
    data_check = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    now = time.time()
    if now - auth_date > max_age:
        return None
    # auth_date из будущего (сверх небольшого clock skew) отклоняем.
    if auth_date > now + 60:
        return None
    try:
        return json.loads(pairs.get("user", "{}"))
    except json.JSONDecodeError:
        return None


@web.middleware
async def auth_middleware(request: web.Request, handler):
    if not request.path.startswith("/api/"):
        return await handler(request)
    # Подпись принимаем только заголовком: initData в URL попадает в логи и историю.
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = validate_init_data(init_data, request.app[BOT_TOKEN_KEY])
    if not user or not user.get("id"):
        return web.json_response({"error": "Недействительные данные Telegram"}, status=401)
    if config.DEMO_ENABLED and user["id"] != request.app[MASTER_ID_KEY]:
        return web.json_response({"error": "Демо доступно только мастеру"}, status=403)
    if (request.path == "/api/day" or request.path.startswith("/api/day/")) and user["id"] != request.app[MASTER_ID_KEY]:
        return web.json_response({"error": "Этот раздел доступен только мастеру"}, status=403)
    request[TG_USER_KEY] = user
    return await handler(request)


def render_page_html() -> str:
    # Плейсхолдеры лежат в JS-строках внутри <script>: экранируем как JS,
    # а не как HTML (сущности в <script> не декодируются).
    def js(value: str) -> str:
        return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")

    name = config.MASTER_DISPLAY_NAME or "Частный мастер маникюра"
    return (
        APP_HTML
        .replace("'__MASTER_NAME__'", js(name))
        .replace("'__MASTER_TAGLINE__'", js(config.MASTER_TAGLINE))
        .replace("'__MASTER_PHOTO__'", js(config.MASTER_PHOTO_URL))
        .replace("'__MASTER_ADDRESS__'", js(config.MASTER_ADDRESS))
        .replace("'__MASTER_MAP_URL__'", js(config.MASTER_MAP_URL))
        .replace("'__MASTER_CONTACT__'", js(config.MASTER_CONTACT))
        .replace("'__MASTER_DIRECTIONS__'", js(config.MASTER_DIRECTIONS))
    )


def render_privacy_html() -> str:
    name = html.escape(config.MASTER_DISPLAY_NAME or "мастер маникюра")
    contacts = []
    if config.MASTER_ADDRESS:
        contacts.append(f"Адрес: {html.escape(config.MASTER_ADDRESS)}")
    if config.MASTER_CONTACT:
        contacts.append(f"Связь: {html.escape(config.MASTER_CONTACT)}")
    if config.MASTER_MAP_URL:
        contacts.append(
            f'<a href="{html.escape(config.MASTER_MAP_URL, quote=True)}" target="_blank" rel="noopener">Открыть карту</a>'
        )
    contact_block = (
        "<p>" + "<br>".join(contacts) + "</p>" if contacts else ""
    )
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark"><title>Политика конфиденциальности</title>
<style>
:root{{color-scheme:light dark;--bg:#F6F1EA;--card:#FFFDF9;--text:#2C2420;--muted:#6F6157;--accent:#7A2E3F;--line:rgba(44,36,32,.14)}}
@media(prefers-color-scheme:dark){{:root{{--bg:#1F1A17;--card:#2B241F;--text:#F0E7DD;--muted:#B4A397;--accent:#D8959F;--line:rgba(240,231,221,.16)}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font-family:system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.5}}
main{{max-width:640px;margin:0 auto;padding:24px 16px 40px}}h1{{font-family:Georgia,"Times New Roman",serif;font-size:24px;margin:0 0 6px}}
h2{{font-size:17px;margin:22px 0 6px}}p,li{{font-size:14px}}.muted{{color:var(--muted);font-size:13px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin:16px 0}}
ul{{padding-left:20px;margin:6px 0}}a{{color:var(--accent)}}
</style></head><body><main>
<h1>Политика конфиденциальности</h1>
<p class="muted">Мастер: {name} · редакция от 22.12.2026</p>
<div class="card">
<h2>Какие данные обрабатываются</h2>
<ul>
<li>имя и номер телефона, которые вы указываете при записи;</li>
<li>ваш Telegram ID и история записей (услуга, дата, время, цена);</li>
<li>технические данные работы бота, необходимые для записи и напоминаний.</li>
</ul>
<h2>Зачем</h2>
<p>Только для записи к мастеру, подтверждения, напоминаний о визите, переноса или отмены записи и повторного приглашения. Данные доступны мастеру; для работы бота используются Telegram и выбранный мастером хостинг.</p>
<h2>Сколько хранятся</h2>
<p>До удаления по вашему запросу или до прекращения работы бота. Резервные копии базы могут сохранять данные до ротации (по умолчанию до 10 ежедневных копий), а сообщения об отдельных записях — оставаться в Telegram. Для уточнения срока хранения выгруженных копий и сообщений обратитесь к мастеру.</p>
<h2>Ваши права</h2>
<p>Вы можете удалить свои данные прямо в боте командой <b>/delete_data</b> или обратившись к мастеру. Команда удаляет профиль и записи, принадлежащие вашему Telegram ID, из рабочей базы. Ручные записи с указанным номером телефона проверяются мастером отдельно, чтобы не удалить чужие данные. Восстановление старых резервных копий и удаление сообщений в Telegram требуют отдельного контроля мастера.</p>
{contact_block}
<p class="muted">Продолжая запись, вы соглашаетесь с обработкой перечисленных данных.</p>
</div>
</main></body></html>"""


async def privacy_page(request: web.Request) -> web.Response:
    return web.Response(text=render_privacy_html(), content_type="text/html")


async def page(request: web.Request) -> web.Response:
    return web.Response(text=render_page_html(), content_type="text/html")


async def favicon(request: web.Request) -> web.Response:
    return web.Response(status=204)


async def services_list(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    return web.json_response({
        "services": [
            {"id": row["id"], "name": row["name"], "price": row["price"], "duration_min": row["duration_min"]}
            for row in db.list_services()
        ]
    })


def _query_int(request: web.Request, name: str) -> int:
    try:
        return int(request.query[name])
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text=f"Некорректный параметр {name}")


async def days_list(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    service_id = _query_int(request, "service_id")
    days = db.available_dates(service_id, days=CLIENT_BOOKING_DAYS)
    today = utc_now().astimezone(LOCAL_TZ).date()
    return web.json_response({
        "today": today.isoformat(),
        "days": [{"date": day.isoformat(), "label": texts.format_day(day)} for day in days],
    })


async def slots_list(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    service_id = _query_int(request, "service_id")
    try:
        day = date.fromisoformat(request.query["date"])
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text="Некорректная дата")
    if not client_day_allowed(day):
        raise web.HTTPBadRequest(text="Запись доступна только на ближайшие 21 день")
    slots = db.available_slots(service_id, day)
    return web.json_response({
        "label": texts.format_day(day),
        "slots": [
            {"time": f"{local_time(slot.isoformat()):%H:%M}", "start": slot.isoformat(), "label": texts.format_day(day)}
            for slot in slots
        ],
    })


async def invite_info(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    user = request[TG_USER_KEY]
    try:
        old = db.get_booking(int(request.query.get("token", "")))
    except ValueError:
        old = None
    if not old or old["status"] != "done" or old["tg_id"] != user["id"]:
        return web.json_response({"error": "Приглашение недействительно"}, status=403)
    catalog = db.get_service(old["service_id"])
    # Старый визит неизменен, но предложение новой записи берёт актуальный прайс.
    offer = catalog if catalog and catalog["is_active"] else None
    windows = []
    if offer:
        for slot in db.next_slots(old["service_id"], limit=4, days=14):
            local = local_time(slot.isoformat())
            windows.append({
                "start": slot.isoformat(),
                "time": f"{local:%H:%M}",
                "label": texts.format_day(local.date()),
            })
    active = db.active_booking_for_client(old["client_id"])
    active_booking = None
    if active:
        current = db.get_booking(active["id"])
        local = local_time(current["start_at"])
        active_booking = {
            **_client_booking_payload(current, db),
            "ics": booking_ics(current, db),
        }
    return web.json_response({
        "service_id": old["service_id"],
        "service_name": offer["name"] if offer else old["service_name"],
        "price": offer["price"] if offer else old["price"],
        "duration_min": offer["duration_min"] if offer else old["duration_min"],
        "service_active": bool(offer),
        "windows": windows,
        "active_booking": active_booking,
        "name": old["client_name"],
        "phone": old["phone"],
    })


async def booking_create(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    user = request[TG_USER_KEY]
    try:
        data = await request.json()
        service_id = int(data["service_id"])
        if data.get("start"):
            # Готовое окно из приглашения: ISO с часовым поясом, сервер сам сверит доступность.
            start = datetime.fromisoformat(str(data["start"]))
            if start.tzinfo is None:
                raise ValueError("Время должно содержать часовой пояс")
        else:
            day = date.fromisoformat(data["date"])
            start = datetime.combine(day, day_time.fromisoformat(data["time"]), LOCAL_TZ)
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest(text="Некорректные данные записи")

    invite_token = data.get("invite_token")
    source, reinvited_from_id = "link", None
    name = (data.get("name") or "").strip()
    phone = (data.get("phone") or "").strip()
    if invite_token:
        try:
            old = db.get_booking(int(invite_token))
        except ValueError:
            old = None
        if not old or old["status"] != "done" or old["tg_id"] != user["id"]:
            return web.json_response({"error": "Приглашение недействительно"}, status=403)
        if db.active_booking_for_client(old["client_id"]):
            return web.json_response(
                {"error": "У вас уже есть активная запись", "code": "active_booking"}, status=409
            )
        name = name or old["client_name"]
        phone = phone or old["phone"]
        source, reinvited_from_id = "reinvite", old["id"]
    if not name:
        name = user.get("first_name", "")
    if not valid_name(name):
        return web.json_response({"error": texts.INVALID_NAME}, status=400)
    if not valid_phone(phone):
        return web.json_response({"error": texts.INVALID_PHONE}, status=400)
    quote = data.get("quote")
    # Старые страницы без явного подтверждения актуального прайса не бронируют.
    # Требуем новое подтверждение и проверяем снимок в той же транзакции.
    if not isinstance(quote, list) or len(quote) != 3:
        return web.json_response({"error": "Обновите приложение и проверьте условия новой записи.", "code": "quote_changed"}, status=409)
    if not client_day_allowed(start.astimezone(LOCAL_TZ).date()):
        return web.json_response({"error": "Запись доступна только на ближайшие 21 день"}, status=400)
    # Клиент и бронь — одна транзакция: при занятом слоте профиль не изменяется.
    try:
        booking_id = db.create_client_with_booking(
            user["id"], name, phone, service_id, start,
            source=source, reinvited_from_id=reinvited_from_id, expected_quote=quote,
            demo=config.DEMO_ENABLED,
        )
    except QuoteChanged as exc:
        return web.json_response({"error": str(exc), "code": "quote_changed"}, status=409)
    except SlotUnavailable:
        return web.json_response({"error": texts.SLOT_TAKEN, "code": "slot_taken"}, status=409)
    except ValueError:
        return web.json_response({"error": "Не удалось создать запись"}, status=400)

    # Бронь зафиксирована: сбой любого уведомления не должен превращать успех в ошибку.
    booking = db.get_booking(booking_id)
    try:
        await bot.send_message(
            booking["tg_id"], texts.confirmation(booking), reply_markup=booking_actions(booking_id)
        )
    except Exception:
        logging.exception("Не удалось отправить клиенту подтверждение записи %s", booking_id)
    try:
        await notify_master(bot, master_id, booking)
    except Exception:
        logging.exception("Не удалось уведомить мастера о записи %s", booking_id)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, local_time(booking["start_at"]).date())
    return web.json_response({"ok": True, "booking": booking_payload(booking, db)})


def booking_payload(booking, db: SalonDB | None = None) -> dict:
    local = local_time(booking["start_at"])
    end = local_time(booking["end_at"])
    return {
        "id": booking["id"],
        "service_name": booking["service_name"],
        "price": booking["price"],
        "duration_min": booking["duration_min"],
        "day_label": texts.format_day(local.date()),
        "time": f"{local:%H:%M}",
        "time_end": f"{end:%H:%M}",
        "ics": booking_ics(booking, db),
    }


def ics_location(address: str = "", map_url: str = "") -> str:
    """LOCATION для .ics: адрес и/или URL карты (без directions/contact).
    Пустая строка — LOCATION в файл не добавляется."""
    parts = [part.strip() for part in (address or "", map_url or "") if part and part.strip()]
    return ", ".join(parts)


def booking_ics(booking, db: SalonDB | None = None) -> dict:
    """Полей для одиночного .ics: время в UTC из записи, название/длительность —
    исторические снимки (SB-11). UID стабилен для цепочки переносов (корень),
    SEQUENCE растёт с каждым переносом — календарь обновляет то же событие."""
    start_utc = datetime.fromisoformat(booking["start_at"]).astimezone(timezone.utc)
    end_utc = datetime.fromisoformat(booking["end_at"]).astimezone(timezone.utc)
    root_id, sequence = (booking["id"], 0)
    if db is not None:
        root_id, sequence = db.reschedule_root_and_count(booking["id"])
    return {
        "uid": f"booking-{root_id}@salon-booking-bot",
        "sequence": sequence,
        "dtstamp": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        "dtstart": start_utc.strftime("%Y%m%dT%H%M%SZ"),
        "dtend": end_utc.strftime("%Y%m%dT%H%M%SZ"),
        "location": ics_location(config.MASTER_ADDRESS, config.MASTER_MAP_URL),
    }


def _client_booking_payload(booking, db: SalonDB | None = None) -> dict:
    local = local_time(booking["start_at"])
    end = local_time(booking["end_at"])
    return {
        "id": booking["id"],
        "service_name": booking["service_name"],
        "price": booking["price"],
        "duration_min": booking["duration_min"],
        "day_label": texts.format_day(local.date()),
        "time": f"{local:%H:%M}",
        "time_end": f"{end:%H:%M}",
        "ics": booking_ics(booking, db),
    }


async def my_active_bookings(request: web.Request) -> web.Response:
    """Активные записи текущего клиента — для входа в «Мою запись» из Mini App."""
    db: SalonDB = request.app[DB_KEY]
    user = request[TG_USER_KEY]
    rows = db.conn.execute(
        f"""
        SELECT b.*, {BOOKING_SERVICE_SELECT}, c.tg_id
        FROM bookings b JOIN clients c ON c.id = b.client_id
        WHERE b.master_id = ? AND c.tg_id = ? AND b.status = 'active'
        ORDER BY b.start_at
        """,
        (db.master_id, user["id"]),
    ).fetchall()
    return web.json_response({"bookings": [_client_booking_payload(row, db) for row in rows]})


def _owned_active_booking(db: SalonDB, user_id: int, booking_id: int):
    booking = db.get_booking(booking_id)
    if not booking or booking["tg_id"] != user_id or booking["status"] != "active":
        return None
    return booking


async def my_reschedule_info(request: web.Request) -> web.Response:
    """Даты, доступные для переноса своей активной записи (историческая длительность)."""
    db: SalonDB = request.app[DB_KEY]
    user = request[TG_USER_KEY]
    booking = _owned_active_booking(db, user["id"], _query_int(request, "booking_id"))
    if not booking:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    days = db.available_dates(
        booking["service_id"], days=CLIENT_BOOKING_DAYS,
        duration_min=booking["duration_min"],
        exclude_booking_id=booking["id"],
        allow_inactive_service=True,
    )
    today = utc_now().astimezone(LOCAL_TZ).date()
    return web.json_response({
        "today": today.isoformat(),
        "days": [{"date": day.isoformat(), "label": texts.format_day(day)} for day in days],
    })


async def my_reschedule_slots(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    user = request[TG_USER_KEY]
    booking = _owned_active_booking(db, user["id"], _query_int(request, "booking_id"))
    if not booking:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    try:
        day = date.fromisoformat(request.query["date"])
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text="Некорректная дата")
    if not client_day_allowed(day):
        raise web.HTTPBadRequest(text="Перенос доступен только на ближайшие 21 день")
    slots = db.available_slots(
        booking["service_id"], day,
        duration_min=booking["duration_min"],
        exclude_booking_id=booking["id"],
        allow_inactive_service=True,
    )
    label = texts.format_day(day)
    return web.json_response({
        "label": label,
        "slots": [
            {"time": f"{local_time(slot.isoformat()):%H:%M}", "start": slot.isoformat(), "label": label}
            for slot in slots
        ],
    })


async def my_reschedule(request: web.Request) -> web.Response:
    """Перенос своей записи из Mini App: те же правила, что в боте (SB-11, атомарно)."""
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    user = request[TG_USER_KEY]
    try:
        data = await request.json()
        booking_id = int(data["booking_id"])
        start = datetime.fromisoformat(str(data["start"]))
        if start.tzinfo is None:
            raise ValueError("Время должно содержать часовой пояс")
    except (ValueError, KeyError, TypeError):
        return web.json_response({"error": "Некорректные данные переноса"}, status=400)
    booking = _owned_active_booking(db, user["id"], booking_id)
    if not booking:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    if not client_day_allowed(start.astimezone(LOCAL_TZ).date()):
        return web.json_response({"error": "Перенос доступен только на ближайшие 21 день"}, status=400)
    try:
        new_id = db.reschedule_booking(booking["id"], start)
    except SlotUnavailable:
        return web.json_response({"error": texts.SLOT_TAKEN, "code": "slot_taken"}, status=409)
    except ValueError:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=400)
    new_booking = db.get_booking(new_id)
    try:
        await bot.send_message(
            new_booking["tg_id"], texts.confirmation(new_booking), reply_markup=booking_actions(new_id)
        )
    except Exception:
        logging.exception("Не удалось отправить клиенту подтверждение переноса %s", new_id)
    try:
        await notify_master(bot, master_id, new_booking, "Запись перенесена")
    except Exception:
        logging.exception("Не удалось уведомить мастера о переносе %s", new_id)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, local_time(booking["start_at"]).date())
    await safe_refresh_open_day(bot, db, master_id, local_time(new_booking["start_at"]).date())
    return web.json_response({"ok": True, "booking": booking_payload(new_booking, db)})


def _master_active_booking(db: SalonDB, booking_id: int):
    booking = db.get_booking(booking_id)
    if not booking or booking["status"] != "active":
        return None
    return booking


async def master_reschedule_info(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    booking = _master_active_booking(db, _query_int(request, "booking_id"))
    if not booking:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    days = db.available_dates(
        booking["service_id"], days=14,
        duration_min=booking["duration_min"],
        exclude_booking_id=booking["id"],
        allow_inactive_service=True,
    )
    today = utc_now().astimezone(LOCAL_TZ).date()
    return web.json_response({
        "today": today.isoformat(),
        "days": [{"date": day.isoformat(), "label": texts.format_day(day)} for day in days],
    })


async def master_reschedule_slots(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    booking = _master_active_booking(db, _query_int(request, "booking_id"))
    if not booking:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    try:
        day = date.fromisoformat(request.query["date"])
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text="Некорректная дата")
    slots = db.available_slots(
        booking["service_id"], day,
        duration_min=booking["duration_min"],
        exclude_booking_id=booking["id"],
        allow_inactive_service=True,
    )
    label = texts.format_day(day)
    return web.json_response({
        "label": label,
        "slots": [
            {"time": f"{local_time(slot.isoformat()):%H:%M}", "start": slot.isoformat(), "label": label}
            for slot in slots
        ],
    })


async def master_reschedule(request: web.Request) -> web.Response:
    """Перенос записи мастером из Mini App (паритет с Telegram-панелью)."""
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    try:
        data = await request.json()
        booking_id = int(data["booking_id"])
        start = datetime.fromisoformat(str(data["start"]))
        if start.tzinfo is None:
            raise ValueError("Время должно содержать часовой пояс")
    except (ValueError, KeyError, TypeError):
        return web.json_response({"error": "Некорректные данные переноса"}, status=400)
    booking = _master_active_booking(db, booking_id)
    if not booking:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    try:
        new_id = db.reschedule_booking(booking["id"], start)
    except SlotUnavailable:
        return web.json_response({"error": texts.SLOT_TAKEN, "code": "slot_taken"}, status=409)
    except ValueError:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=400)
    new_booking = db.get_booking(new_id)
    notify_failed = False
    if new_booking["tg_id"]:
        try:
            await bot.send_message(new_booking["tg_id"], texts.confirmation(new_booking))
        except Exception:
            notify_failed = True
            logging.exception("Не удалось уведомить клиента о переносе %s", new_id)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, local_time(booking["start_at"]).date())
    await safe_refresh_open_day(bot, db, master_id, local_time(new_booking["start_at"]).date())
    return web.json_response({"ok": True, "notification_failed": notify_failed, "booking": booking_payload(new_booking, db)})


async def my_cancel(request: web.Request) -> web.Response:
    """Отмена своей записи из Mini App с уведомлением мастера."""
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    user = request[TG_USER_KEY]
    try:
        data = await request.json()
        booking_id = int(data["booking_id"])
    except (ValueError, KeyError, TypeError):
        return web.json_response({"error": "Некорректный номер записи"}, status=400)
    booking = _owned_active_booking(db, user["id"], booking_id)
    if not booking:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    try:
        cancelled = db.cancel_booking(booking["id"])
    except ValueError:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    try:
        await notify_master(bot, master_id, cancelled, "Запись отменена")
    except Exception:
        logging.exception("Не удалось уведомить мастера об отмене %s", booking_id)
    try:
        await bot.send_message(
            user["id"], "Запись отменена. Записаться заново можно через /start."
        )
    except Exception:
        logging.exception("Не удалось уведомить клиента об отмене %s", booking_id)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, local_time(cancelled["start_at"]).date())
    return web.json_response({"ok": True})


def master_day_payload(db: SalonDB, day: date, now: datetime | None = None) -> dict:
    now = now or utc_now()
    bookings = bookings_for_day(db, day)
    free_slots = free_slots_for_day(db, day, now)
    schedule = db.conn.execute(
        "SELECT * FROM schedules WHERE master_id = ? AND weekday = ?",
        (db.master_id, day.weekday()),
    ).fetchone()
    closed = not schedule or not schedule["is_working"]
    items = []
    if not closed:
        for booking in bookings:
            start_local = local_time(booking["start_at"])
            end_local = local_time(booking["end_at"])
            items.append({
                "type": "booking", "id": booking["id"],
                "start": f"{start_local:%H:%M}", "end": f"{end_local:%H:%M}",
                "client": booking["client_name"], "service": booking["service_name"],
                "phone": booking["phone"], "duration_min": booking["duration_min"],
                "price": texts.money(booking["price"]), "source": booking["source"],
                "past": end_local <= now,
            })
        items.extend(
            {"type": "free", "start": slot["start"], "end": slot["end"]}
            for slot in compress_free_slots(free_slots, timedelta(minutes=db.get_master()["slot_step_min"]))
        )
        if schedule["break_start"] and schedule["break_end"]:
            items.append({"type": "break", "start": schedule["break_start"], "end": schedule["break_end"]})
        blocks = db.conn.execute(
            "SELECT * FROM blocks WHERE master_id = ? AND date = ?",
            (db.master_id, day.isoformat()),
        ).fetchall()
        for block in blocks:
            items.append({
                "type": "block", "id": block["id"],
                "start": block["start_time"], "end": block["end_time"],
                "reason": block["reason"] or "Блок",
            })
        items.sort(key=lambda item: item["start"])
    today = now.astimezone(LOCAL_TZ).date()
    return {
        "date": day.isoformat(),
        "title": texts.day_title(day, today).removeprefix("📅 "),
        "summary": texts.day_summary(len(bookings), sum(item["type"] == "free" for item in items)),
        "revenue": f"Стоимость записей: {texts.money(sum(row['price'] for row in bookings))}",
        "closed": closed,
        "items": items,
        "today": today.isoformat(),
        "prev": (day - timedelta(days=1)).isoformat(),
        "next": (day + timedelta(days=1)).isoformat(),
    }


async def day_view(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    raw = request.query.get("date")
    try:
        day = date.fromisoformat(raw) if raw else utc_now().astimezone(LOCAL_TZ).date()
    except ValueError:
        raise web.HTTPBadRequest(text="Некорректная дата")
    return web.json_response(master_day_payload(db, day))


async def day_cancel(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    try:
        data = await request.json()
        booking_id = int(data["booking_id"])
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest(text="Некорректный номер записи")
    try:
        booking = db.cancel_booking(booking_id)
    except ValueError:
        return web.json_response({"error": texts.BOOKING_NOT_FOUND}, status=404)
    notification_failed = False
    if booking["tg_id"]:
        try:
            await bot.send_message(booking["tg_id"], texts.ADMIN_CLIENT_CANCELLED)
        except Exception:
            notification_failed = True
            logging.exception("Не удалось уведомить клиента об отмене записи %s", booking_id)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, local_time(booking["start_at"]).date())
    return web.json_response({"ok": True, "notification_failed": notification_failed})


async def day_booking(request: web.Request) -> web.Response:
    """Ручная запись клиента мастером из свободного окна."""
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    try:
        data = await request.json()
        service_id = int(data["service_id"])
        day = date.fromisoformat(data["date"])
        start = datetime.combine(day, day_time.fromisoformat(data["time"]), LOCAL_TZ)
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest(text="Некорректные данные записи")
    name = (data.get("name") or "").strip()
    phone = (data.get("phone") or "").strip()
    if not valid_name(name):
        return web.json_response({"error": texts.INVALID_NAME}, status=400)
    if not valid_phone(phone):
        return web.json_response({"error": texts.INVALID_PHONE}, status=400)
    # Клиент и бронь — одна транзакция: при занятом слоте клиент не остаётся без записи.
    try:
        booking_id = db.create_client_with_booking(
            None, name, phone, service_id, start, source="manual"
        )
    except SlotUnavailable:
        return web.json_response({"error": texts.SLOT_TAKEN, "code": "slot_taken"}, status=409)
    except ValueError:
        return web.json_response({"error": "Не удалось создать запись"}, status=400)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, day)
    booking = db.get_booking(booking_id)
    return web.json_response({"ok": True, "booking_id": booking_id, "client": booking["client_name"]})


async def day_block(request: web.Request) -> web.Response:
    """Блокировка интервала времени — та же db.add_block, что и в Telegram-меню."""
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    try:
        data = await request.json()
        day = date.fromisoformat(data["date"])
        reason = (data.get("reason") or "").strip() or None
        block_id = db.add_block(day, str(data["start"]), str(data["end"]), reason)
    except (KeyError, TypeError):
        raise web.HTTPBadRequest(text="Некорректные данные блокировки")
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, day)
    return web.json_response({"ok": True, "block_id": block_id})


async def day_unblock(request: web.Request) -> web.Response:
    db: SalonDB = request.app[DB_KEY]
    bot = request.app[BOT_KEY]
    master_id = request.app[MASTER_ID_KEY]
    try:
        data = await request.json()
        block = db.delete_block(int(data["block_id"]))
    except (ValueError, KeyError, TypeError):
        return web.json_response({"error": "Блок не найден"}, status=404)
    from day_widget import safe_refresh_open_day

    await safe_refresh_open_day(bot, db, master_id, date.fromisoformat(block["date"]))
    return web.json_response({"ok": True})


async def healthz(request: web.Request) -> web.Response:
    """Техническая проверка доступности приложения и SQLite. Без авторизации,
    но и без внутренностей: ни путей, ни SQL, ни traceback в ответе."""
    db: SalonDB = request.app[DB_KEY]
    try:
        # Читаем реальную таблицу: SELECT 1 не заметил бы потерю/повреждение файла БД.
        db.conn.execute("SELECT 1 FROM masters LIMIT 1").fetchone()
    except Exception:
        logging.error("healthz: SQLite недоступна", exc_info=True)
        return web.json_response({"status": "error"}, status=503)
    return web.json_response({"status": "ok"})


def create_app(bot, db: SalonDB, master_id: int, bot_token: str) -> web.Application:
    app = web.Application(middlewares=[auth_middleware])
    app[BOT_KEY] = bot
    app[DB_KEY] = db
    app[MASTER_ID_KEY] = master_id
    app[BOT_TOKEN_KEY] = bot_token
    app.router.add_get("/", page)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/privacy", privacy_page)
    app.router.add_get("/favicon.ico", favicon)
    app.router.add_get("/app", page)
    app.router.add_get("/app/master", page)
    app.router.add_get("/api/services", services_list)
    app.router.add_get("/api/days", days_list)
    app.router.add_get("/api/slots", slots_list)
    app.router.add_get("/api/invite", invite_info)
    app.router.add_post("/api/booking", booking_create)
    app.router.add_get("/api/my/active", my_active_bookings)
    app.router.add_get("/api/my/reschedule", my_reschedule_info)
    app.router.add_get("/api/my/reschedule/slots", my_reschedule_slots)
    app.router.add_post("/api/my/reschedule", my_reschedule)
    app.router.add_post("/api/my/cancel", my_cancel)
    app.router.add_get("/api/day", day_view)
    app.router.add_get("/api/day/reschedule", master_reschedule_info)
    app.router.add_get("/api/day/reschedule/slots", master_reschedule_slots)
    app.router.add_post("/api/day/reschedule", master_reschedule)
    app.router.add_post("/api/day/cancel", day_cancel)
    app.router.add_post("/api/day/booking", day_booking)
    app.router.add_post("/api/day/block", day_block)
    app.router.add_post("/api/day/unblock", day_unblock)
    return app


async def run(bot, db: SalonDB, master_id: int, bot_token: str, port: int) -> None:
    runner = web.AppRunner(create_app(bot, db, master_id, bot_token))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    logging.info("Mini App сервер слушает порт %s", port)
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
