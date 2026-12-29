import hashlib
import json
import logging
from datetime import datetime

from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.methods.base import TelegramMethod
from aiogram.types import InlineKeyboardMarkup, Message

import config
import texts
from config import WIDGETS_ENABLED
from database import SalonDB, SlotUnavailable, local_time, service_quote
from keyboards import booking_actions, reinvite_fallback, reinvite_keyboard
from notifications import notify_master


class SendWidget(TelegramMethod[Message]):
    chat_id: int
    html: str
    height: int | None = None
    chat_data: str
    caption: str
    allow_queries: bool = True
    reply_markup: InlineKeyboardMarkup | None = None

    @property
    def __returning__(self):
        return Message

    @property
    def __api_method__(self):
        return "sendWidget"


class AnswerWidgetQuery(TelegramMethod[bool]):
    widget_query_id: str
    data: str

    @property
    def __returning__(self):
        return bool

    @property
    def __api_method__(self):
        return "answerWidgetQuery"


class EditMessageWidgetData(TelegramMethod[bool]):
    chat_id: int
    message_id: int
    chat_data: str

    @property
    def __returning__(self):
        return bool

    @property
    def __api_method__(self):
        return "editMessageWidgetData"


WIDGET_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="color-scheme" content="light dark"><title>Время для маникюра</title>
<style>
:root{color-scheme:light dark;--target:44px;--salon-text:#2C2420;--salon-muted:#6F6157;--salon-accent:#7A2E3F;--salon-chip:#F1E4DE;--salon-chip-text:#2C2420;--salon-selected:#7A2E3F;--salon-selected-text:#FFFDF9}
@media(prefers-color-scheme:dark){:root{--salon-text:#F0E7DD;--salon-muted:#B4A397;--salon-accent:#D8959F;--salon-chip:#3D2C30;--salon-chip-text:#F0E7DD;--salon-selected:#D8959F;--salon-selected-text:#2B161B}}
body{margin:0;background:var(--tg-theme-bg-color,#F6F1EA)}main{position:relative;overflow:hidden;padding:16px;border-radius:22px;font-family:ui-rounded,system-ui,sans-serif;line-height:1.45;color:var(--salon-text);background:linear-gradient(145deg,#F1E4DE,#FFFDF9)}
@media(prefers-color-scheme:dark){main{background:linear-gradient(145deg,#3D2C30,var(--tg-theme-bg-color,#1F1A17))}}
main::before,main::after{content:'';position:absolute;border-radius:50%;background:rgba(255,255,255,.3);pointer-events:none}main::before{width:120px;height:120px;right:-35px;top:-42px}main::after{width:140px;height:140px;left:-48px;bottom:-65px}
@media(prefers-color-scheme:dark){main::before,main::after{background:rgba(230,164,189,.1)}}main>*{position:relative;z-index:1}
h1{font-size:19px;line-height:1.25;margin:0 0 7px}#title{font-size:14px;font-weight:600;margin:0 0 3px}#subtitle{font-size:13px;color:var(--salon-muted);margin:0 0 12px}
h2{font-size:14px;font-weight:700;margin:12px 0 6px}ul{list-style:none;padding:0;margin:0;display:flex;flex-wrap:wrap;gap:8px}li{margin:0}
button{min-height:var(--target);min-width:var(--target);padding:8px 15px;border:1px solid rgba(133,73,96,.16);border-radius:999px;background:var(--salon-chip);color:var(--salon-chip-text);font:inherit;font-weight:600;cursor:pointer;transition:background-color .16s,color .16s,opacity .16s,transform .16s}
button:focus-visible{outline:3px solid var(--salon-accent);outline-offset:2px}button:disabled{opacity:.5;cursor:default}button.selected{background:var(--salon-selected);color:var(--salon-selected-text);opacity:1;transform:scale(1.04)}
button.leaving{opacity:0;transform:scale(.85)}button:hover{transform:translateY(-1px)}
#status{min-height:20px;color:var(--salon-muted);font-size:13px;line-height:1.4;margin:12px 0 0}.trust{font-size:12px;color:var(--salon-muted);margin:14px 0 0;padding-top:10px;border-top:1px solid rgba(139,106,120,.18)}
#success{text-align:center;padding:32px 4px 18px}.success-icon{font-size:42px}.success-title{font-size:20px;font-weight:700;margin:5px 0}#success-details{font-size:15px;margin:0}#success-note{font-size:12px;color:var(--salon-muted);margin:7px 0 0}#success-service{margin:18px 0 0;padding-top:12px;border-top:1px solid rgba(139,106,120,.18);font-weight:600}
@media(prefers-reduced-motion:reduce){button{transition-duration:.01s}}
</style></head><body><main><h1 id="headline">💅 Пора обновить маникюр! ✨</h1><p id="title"></p><p id="subtitle"></p><div id="slots"></div><p id="status" aria-live="polite"></p><div id="success" hidden><div class="success-icon">💅</div><div class="success-title">Вы записаны!</div><p id="success-details"></p><p id="success-note">Напомним за 24 часа</p><p id="success-service"></p></div><p class="trust">Перенос и отмена — в один тап</p></main>
<script>
const W=window.TelegramWidget,root=document.getElementById('slots'),status=document.getElementById('status');
let buttons=[];
function showSuccess(label){
 root.hidden=true;status.hidden=true;document.getElementById('title').hidden=true;document.getElementById('subtitle').hidden=true;document.getElementById('headline').hidden=true;
 let data={};try{data=JSON.parse(W.chatData||'{}')}catch(e){}
 document.getElementById('success').hidden=false;document.getElementById('success-details').textContent=label;
 document.getElementById('success-service').textContent=(data.service||'')+' · '+new Intl.NumberFormat('ru-RU').format(data.price||0)+' ₽';
}
function render(data){
 buttons=[];root.hidden=false;status.hidden=false;document.getElementById('title').hidden=false;document.getElementById('subtitle').hidden=false;document.getElementById('headline').hidden=false;document.getElementById('success').hidden=true;status.textContent=data.notice||'';let day='',list=null;
 (data.slots||[]).forEach(slot=>{
  if(slot.d!==day){day=slot.d;let heading=document.createElement('h2');heading.textContent=day;root.appendChild(heading);list=document.createElement('ul');root.appendChild(list)}
  let item=document.createElement('li'),button=document.createElement('button');button.type='button';button.textContent=slot.t;button.setAttribute('data-slot',slot.s);buttons.push(button);
  button.addEventListener('click',()=>{
   buttons.forEach(b=>b.disabled=true);button.classList.add('selected');button.setAttribute('aria-pressed','true');status.textContent='Проверяем…';
   W.request('book:'+data.o+':'+data.q+':'+slot.s).then(answer=>{
    let result={};try{result=JSON.parse(answer.result||'{}')}catch(e){}
    if(result.status==='booked'){showSuccess(result.label||slot.d+', '+slot.t);return}
    if(result.status==='exists'){status.textContent='У вас уже есть активная запись.';return}
    status.textContent=result.status==='stale'?'Время или условия изменились, проверьте снова':'Не удалось записаться. Попробуйте ещё раз.';
    button.classList.remove('selected');button.removeAttribute('aria-pressed');buttons.forEach(b=>b.disabled=false);
   },error=>{status.textContent='Ошибка: '+error.code;button.classList.remove('selected');button.removeAttribute('aria-pressed');buttons.forEach(b=>b.disabled=false)});
  });item.appendChild(button);list.appendChild(item);
 });
 if(!(data.slots||[]).length&&!data.notice)status.textContent='Ближайшие две недели заняты — выберите «Другая дата» под сообщением.';
}
function draw(){
 let data={};try{data=JSON.parse(W.chatData||'{}')}catch(e){}
 document.getElementById('headline').textContent=data.headline||'💅 Пора обновить маникюр! ✨';
 document.getElementById('title').textContent=data.title||'';document.getElementById('subtitle').textContent=data.subtitle||'';
 if(data.success){showSuccess(data.success);return}
 let fresh=data.slots||[],stale=false;buttons.forEach(button=>{if(!fresh.some(slot=>slot.s===button.getAttribute('data-slot'))){button.classList.add('leaving');stale=true}});
 if(stale){setTimeout(()=>{root.innerHTML='';render(data)},160);return}
 root.innerHTML='';render(data);
}
W.onEvent('chatDataChanged',draw);draw();W.ready();
</script></body></html>"""


def offered_service(db: SalonDB, booking):
    return db.get_service(booking["service_id"])


def quote_token(service) -> str:
    payload = json.dumps(service_quote(service), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def widget_header(booking, service=None) -> dict:
    name = service["name"] if service else booking["service_name"]
    price = service["price"] if service else booking["price"]
    duration = service["duration_min"] if service else booking["duration_min"]
    return {
        "headline": texts.WIDGET_HEADLINE,
        "title": f"{name} · {texts.money(price)} · {duration} мин",
        "subtitle": texts.WIDGET_SUBTITLE,
    }


def widget_state(db: SalonDB, booking, notice: str = "") -> str:
    service = offered_service(db, booking)
    slots = db.next_slots(booking["service_id"], limit=7, days=14)
    return json.dumps(
        {
            "o": booking["id"],
            "q": quote_token(service) if service else "",
            **widget_header(booking, service),
            "slots": [
                {
                    "d": texts.format_day(local_time(slot.isoformat()).date()),
                    "t": f"{local_time(slot.isoformat()):%H:%M}",
                    "s": slot.isoformat(),
                }
                for slot in slots
            ],
            "notice": notice,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def widget_height(db: SalonDB, booking) -> int:
    slots = db.next_slots(booking["service_id"], limit=7, days=14)
    days = {local_time(slot.isoformat()).date() for slot in slots}
    return min(400, max(220, 175 + 55 * max(1, len(days))))


async def send_reinvite_message(bot, db: SalonDB, booking) -> bool:
    if not db.list_services():
        # Активных услуг нет — не обещаем запись. Приглашение не помечается
        # отправленным и уйдёт, когда мастер снова включит услуги.
        return False
    service = offered_service(db, booking)
    if service and service["is_active"]:
        caption = (
            f"{texts.WIDGET_HEADLINE}\n{service['name']} · "
            f"{texts.money(service['price'])} — выберите удобное время"
        )
    else:
        caption = texts.reinvite_service_offline(booking["service_name"])
    fallback = reinvite_fallback(booking["id"])
    if config.WEBAPP_PUBLIC_URL:
        await bot.send_message(
            booking["tg_id"], caption, reply_markup=reinvite_keyboard(booking["id"])
        )
        if booking["demo_mode"]:
            await bot.send_message(booking["tg_id"], texts.DEMO_CLIENT_RETURN)
        return True
    if WIDGETS_ENABLED and service and service["is_active"] and db.next_slots(booking["service_id"], limit=1, days=14):
        try:
            await bot(SendWidget(
                chat_id=booking["tg_id"],
                html=WIDGET_HTML,
                height=widget_height(db, booking),
                chat_data=widget_state(db, booking),
                caption=caption,
                reply_markup=fallback,
            ))
            if booking["demo_mode"]:
                await bot.send_message(booking["tg_id"], texts.DEMO_CLIENT_RETURN)
            return True
        except Exception as exc:
            logging.warning("Виджет недоступен, отправляем кнопки: %s", exc)
    await bot.send_message(booking["tg_id"], caption, reply_markup=fallback)
    if booking["demo_mode"]:
        await bot.send_message(booking["tg_id"], texts.DEMO_CLIENT_RETURN)
    return True


async def handle_widget_update(update, bot, db: SalonDB, master_id: int):
    query = getattr(update, "widget_query", None)
    if not query:
        return UNHANDLED

    async def answer(status: str, label: str | None = None) -> None:
        payload = {"status": status}
        if label:
            payload["label"] = label
        await bot(AnswerWidgetQuery(
            widget_query_id=query["id"],
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        ))

    # Виджеты доступны только в личном чате с самим пользователем.
    sender = query.get("from", {}).get("id")
    if not sender or query.get("chat", {}).get("id") != sender:
        await answer("invalid")
        return True
    if config.DEMO_ENABLED and sender != master_id:
        await answer("invalid")
        return True

    if query["data"].startswith("open:"):
        from day_widget import handle_day_open

        return await handle_day_open(query, bot, db, master_id, answer)

    try:
        action, old_id, shown_quote, start_text = query["data"].split(":", 3)
        old = db.get_booking(int(old_id))
        if (
            action != "book" or not old or old["status"] != "done"
            or old["tg_id"] != query["from"]["id"] or not old["is_active"]
        ):
            await answer("invalid")
            return True
        active = db.active_booking_for_client(old["client_id"])
        if active:
            await answer("exists")
            return True
        service = offered_service(db, old)
        if not service or shown_quote != quote_token(service):
            refreshed = widget_state(db, old, "Условия изменились. Проверьте стоимость и время заново.")
            await bot(EditMessageWidgetData(
                chat_id=query["chat"]["id"], message_id=query["message_id"], chat_data=refreshed
            ))
            await answer("stale")
            return True
        start = datetime.fromisoformat(start_text)
        if start not in db.next_slots(old["service_id"], limit=7, days=14):
            refreshed = widget_state(db, old, "Это время только что заняли, выберите другое")
            try:
                await bot(EditMessageWidgetData(
                    chat_id=query["chat"]["id"], message_id=query["message_id"], chat_data=refreshed
                ))
            except Exception:
                logging.exception("Не удалось обновить виджет записи %s", old["id"])
            await answer("stale")
            return True
        booking_id = db.create_booking(
            old["client_id"], old["service_id"], start,
            source="reinvite", reinvited_from_id=old["id"], expected_quote=service_quote(service),
        )
        booking = db.get_booking(booking_id)
        local = local_time(start.isoformat())
        label = f"{texts.format_day(local.date())}, {local:%H:%M}"
        await answer("booked", label)
        try:
            await bot(EditMessageWidgetData(
                chat_id=query["chat"]["id"], message_id=query["message_id"],
                chat_data=json.dumps({
                    "o": old["id"], "success": label,
                    "service": booking["service_name"], "price": booking["price"],
                }, ensure_ascii=False, separators=(",", ":")),
            ))
        except Exception:
            logging.exception("Не удалось обновить виджет после записи %s", booking_id)
        booking = db.get_booking(booking_id)
        await bot.send_message(
            booking["tg_id"], texts.confirmation(booking), reply_markup=booking_actions(booking_id)
        )
        await notify_master(bot, master_id, booking)
        from day_widget import refresh_open_day

        await refresh_open_day(bot, db, master_id, local.date())
        return True
    except (SlotUnavailable, ValueError, KeyError):
        try:
            old = db.get_booking(int(query["data"].split(":", 2)[1]))
            if old:
                refreshed = widget_state(db, old, "Это время только что заняли, выберите другое")
                await bot(EditMessageWidgetData(
                    chat_id=query["chat"]["id"], message_id=query["message_id"], chat_data=refreshed
                ))
            await answer("stale")
        except Exception:
            logging.exception("Не удалось ответить виджету")
        return True
    except Exception:
        logging.exception("Ошибка обработки widget_query")
        await answer("error")
        return True
