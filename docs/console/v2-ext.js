/* Web console v2 extension (2026-10-27). Needs window.RC exposed by v2.html.
   Source of truth for the inline <script id="rc-ext"> block in v2.html. Uses only existing /api/console/* endpoints. */
(()=>{"use strict";
const R=window.RC;if(!R)return;
const {V,A,api,safe,card,tbl,opts,badge,E,N,val,fmt,cut,toast,modal,closeModal,NAV,ST,BC}=R;
Object.assign(ST,{confirmed:'تأییدشده توسط مالک',ready_for_review:'آماده برای بازبینی'});
Object.assign(BC,{confirmed:'info',ready_for_review:'warn'});
const toTeh=t=>{const m=/^(\d\d):(\d\d)$/.exec(t||'');if(!m)return '—';const x=(+m[1]*60+ +m[2]+210)%1440;return String(Math.floor(x/60)).padStart(2,'0')+':'+String(x%60).padStart(2,'0')};

/* ---------- قوانین / تنظیمات (هم‌قرارداد با PV) ---------- */
const RF=[['daily_edit_count','تعداد ویرایش روزانه',0,50],['mob_posts_per_run','پست Mob در هر اجرا',0,10],['freshness_hours','تازگی (ساعت)',1,168],['ai_daily_limit_groq','سهمیهٔ Groq',0,5000],['ai_daily_limit_openrouter','سهمیهٔ OpenRouter',0,5000],['caption_max_chars','حداکثر نویسهٔ کپشن',50,4000]];
let RU={version:0,rules:{}};
V.rules=async()=>{
const [r,ch]=await Promise.all([api('/api/console/rules'),safe('/api/console/channels')]);
RU={version:r.version,rules:r.rules||{}};
const x=RU.rules,q=x.quiet_hours&&typeof x.quiet_hours==='object'?x.quiet_hours:{};
const validTime=t=>typeof t==='string'&&/^([01]\d|2[0-3]):[0-5]\d$/.test(t);
const qs=validTime(q.start)?q.start:null,qe=validTime(q.end)?q.end:null;
const dg=validTime(x.digest_window_utc)?x.digest_window_utc:null;
const quietStatus=q.enabled===true?'فعال':q.enabled===false?'غیرفعال':'وضعیت در config مشخص نیست';
const quietWindow=qs&&qe
 ? (q.enabled===true||q.enabled===false?quietStatus+' · ':'')+'UTC '+qs+' تا '+qe+' · تهران '+toTeh(qs)+' تا '+toTeh(qe)
 : 'در config ثبت نشده';
const chs=ch.items||[],test=chs.filter(c=>c.role==='test'&&N(c.enabled)),prod=chs.filter(c=>c.role==='production');
const num=f=>`<div><label>${f[1]}</label><input type="number" id="r_${f[0]}" min="${f[2]}" max="${f[3]}" value="${N(x[f[0]])}"></div>`;
return card(`تنظیمات اصلی · نسخهٔ ${N(r.version)}`,`<div class="s">تیک‌تاک: بدون سقف<br>Mob X: معاف از سقف و ساعت سکوت</div><div class="grid g2">${RF.slice(0,2).map(num).join('')}</div><div class="s" style="margin-top:10px">مقادیر از API تنظیمات خوانده می‌شوند؛ این صفحه سقف روزانهٔ تیک‌تاک را نمایش یا تغییر نمی‌دهد.</div>`)
+card('ساعت سکوت تیک‌تاک (مقدار ثبت‌شده در config)',`<div class="chips"><div class="chip">${E(quietWindow)}</div></div><div class="s">پنجرهٔ خلاصه: ${E(dg||'در config ثبت نشده')}${dg?' UTC':''}</div>`)
+card('مقصد انتشار',`<div class="chips"><div class="chip"><b>TEST</b> ${test.length?E(test.map(c=>c.label).join('، ')):'<span class="mut">کانال فعالی نیست</span>'}<span class="bd ok">فعال</span></div><div class="chip"><b>MAIN</b><span class="bd bad lock">قفل</span></div></div><div class="s">کانال اصلی قفل است و فقط با تأیید روشن مالک باز می‌شود؛ از این صفحه قابل تغییر نیست (${prod.length?prod.length+' کانال اصلی ثبت‌شده، غیرفعال':'کانال اصلی ثبت نشده'}).</div>`)
+card('محدودیت‌ها و ترجمه',`<div class="grid g4">${RF.slice(2).map(num).join('')}</div><div class="grid g4"><div><label>ترتیب AI</label><select id="r_ord">${opts([['groq,openrouter','Groq سپس OpenRouter'],['openrouter,groq','OpenRouter سپس Groq'],['groq','فقط Groq'],['openrouter','فقط OpenRouter']],(x.ai_provider_order||[]).join(','))}</select></div></div><label>شروع اخبار Mob (ISO، خالی = بدون محدودیت)</label><input id="r_mob" dir="ltr" value="${E(x.mob_since_cutoff||'')}"><label><input type="checkbox" id="r_tr" ${x.translate_enabled?'checked':''}> ترجمهٔ خودکار فعال باشد</label><div class="row" style="margin-top:14px"><span class="bd warn lock">انتشار: غیرفعال (قفل)</span><span class="bd info lock">فقط کانال تست (قفل)</span></div><div class="row" style="margin-top:16px"><button class="btn" data-a="rSave">ذخیره</button></div>`);
};
A.rSave=async()=>{const rules={...RU.rules};
for(const f of RF){const v=Number(val('r_'+f[0]));if(!Number.isInteger(v)||v<f[2]||v>f[3])return toast('«'+f[1]+'» باید عددی بین '+f[2]+' و '+f[3]+' باشد','bad');rules[f[0]]=v}
rules.ai_provider_order=val('r_ord').split(',');rules.mob_since_cutoff=val('r_mob').trim();rules.translate_enabled=document.getElementById('r_tr').checked;
try{await api('/api/console/rules',{method:'PUT',body:{base_version:RU.version,rules}});toast('ذخیره شد','ok')}catch(e){toast(e.message==='version_conflict'?'قوانین هم‌زمان تغییر کرده؛ دوباره بارگذاری شد':'خطا: '+e.message,'bad')}
R.go(R.cur)};

/* ---------- حالت فوری (فقط لینک رسمی Mob X؛ فقط کانال تست) ---------- */
const INS=R.INS||(R.INS={link:null});
V.inst=async()=>{
const [l,j]=await Promise.all([safe('/api/console/links'),safe('/api/console/jobs?limit=100')]);
const jobBy={};for(const x of (j.items||[]))if(x.panel_link_id!=null)jobBy[x.panel_link_id]=x;
const step2=INS.link?card('مرحلهٔ ۲ · تأیید',`<div class="s">این لینک است؟</div><div style="margin:8px 0"><code>${E(INS.link.url)}</code></div><div class="row"><button class="btn" data-a="insOk" data-id="${N(INS.link.id)}">✅ تأیید و شروع</button><button class="btn g" data-a="insNo" data-id="${N(INS.link.id)}">✖ لغو</button></div>`):'';
const act=x=>{if(x.status==='pending')return `<button class="btn sm" data-a="insOk" data-id="${x.id}">تأیید</button> <button class="btn g sm" data-a="insNo" data-id="${x.id}">لغو</button>`;const jb=jobBy[x.id];return jb?`<button class="btn g sm" data-a="jView" data-id="${E(jb.id)}">جزئیات کار</button>`:'—'};
return card('حالت فوری · فقط کانال تست',`<div class="s">فقط پست رسمی <code>x.com/mobgamesstudios/status/…</code>. ذخیره → تأیید → پردازش → پیش‌نمایش در PV → تأیید شما در PV → ارسال به کانال تست (اخبار Mob مشمول ساعت سکوت و سقف روزانه نیست). انتشار در کانال اصلی وجود ندارد.</div><div class="row" style="margin-top:10px"><div><label>مرحلهٔ ۱ · لینک پست</label><input id="ins_u" dir="ltr" placeholder="https://x.com/mobgamesstudios/status/…"></div><button class="btn" data-a="insAdd">ذخیره و بررسی</button></div>`)
+step2
+card('لینک‌های اخیر',l.ok===false?`<div class="empty">${E(l.error)}</div>`:tbl([['لینک',x=>`<code>${E(x.url)}</code>`],['وضعیت لینک',x=>badge(x.status)],['وضعیت کار',x=>jobBy[x.id]?badge(jobBy[x.id].status):'—'],['ذخیره',x=>fmt(x.created_at)],['',act]],l.items||[],'لینکی نیست'))};
A.insAdd=async()=>{const u=val('ins_u').trim();if(!u)return toast('لینک را بنویس','bad');const r=await api('/api/console/links',{method:'POST',body:{url:u}});INS.link=r.link;toast('ذخیره شد؛ تأیید کن','ok');R.go('inst')};
A.insOk=async el=>{await api('/api/console/links/'+N(el.dataset.id)+'/confirm',{method:'POST',body:{}});INS.link=null;toast('تأیید شد؛ کار ثبت شد','ok');R.go('inst')};
A.insNo=async el=>{await api('/api/console/links/'+N(el.dataset.id)+'/cancel',{method:'POST',body:{}});INS.link=null;toast('لغو شد','ok');R.go('inst')};

/* ---------- گزارش (فقط خواندنی) ---------- */
V.report=async()=>{
 const [d,s,q,g,o]=await Promise.all([
  safe('/api/console/digest'),
  safe('/api/status'),
  safe('/api/brain/owner-console/queue-summary'),
  safe('/api/brain/ai-provider/status?provider=groq'),
  safe('/api/brain/ai-provider/status?provider=openrouter')
 ]);
 const labels={info:'اطلاع',success:'موفق',error:'خطا',ai_success:'AI موفق',ai_error:'AI خطا'};
 const windowText=d.window?('از '+fmt(d.window.started_at)+' تا '+fmt(d.window.ends_at)):'هنوز پنجرهٔ خلاصه ثبت نشده است';
 const counts=(d.counts||[]).map(x=>'<span class="chip">'+E(labels[x.category]||x.category)+' <b>'+N(x.count)+'</b></span>').join('');
 const events=(d.events||[]).map(x=>({
  when:fmt(x.occurred_at),category:labels[x.category]||x.category,
  source:x.source||'—',title:x.title||'—'
 }));
 const digestCard=card('خلاصهٔ ۲۴ ساعت',
  '<div class="s">'+E(windowText)+'</div>'+
  (d.ok===false?'<div class="empty">دریافت خلاصه ناموفق بود: '+E(d.error||'خطا')+'</div>':
   (counts?'<div class="chips" style="margin-top:10px">'+counts+'</div>':'<div class="empty">در این پنجره رخدادی ثبت نشده است.</div>')));
 const eventsCard=card('رخدادهای خلاصه',
  tbl([['زمان',x=>E(x.when)],['دسته',x=>E(x.category)],['منبع',x=>E(x.source)],['شرح',x=>cut(x.title,180)]],events,'رخدادی در پنجرهٔ فعال نیست'));
 const statusBody=s.ok===false?'<div class="empty">وضعیت Worker در دسترس نیست: '+E(s.error||'خطا')+'</div>':
  '<div class="chips"><span class="chip">سرویس <b>'+E(s.service||'—')+'</b></span>'+
  '<span class="chip">دیتابیس <b>'+((s.capabilities&&s.capabilities.database)?'آماده':'نامشخص')+'</b></span>'+
  '<span class="chip">عامل <b>'+((s.agent&&N(s.agent.enabled)===1)?'فعال':'غیرفعال')+'</b></span>'+
  '<span class="chip">انتشار <b>'+((s.capabilities&&s.capabilities.publishing)?'فعال':'غیرفعال')+'</b></span></div>';
 const statusCard=card('وضعیت Worker',statusBody);
 const queueBody=q.ok===false?'<div class="empty">وضعیت صف در دسترس نیست: '+E(q.error||'خطا')+'</div>':
  '<div class="chips">'+Object.entries(q.queue_counts||{}).map(([k,v])=>'<span class="chip">'+E(ST[k]||k)+' <b>'+N(v)+'</b></span>').join('')+
  '<span class="chip">ارسال امروز <b>'+N(q.sent_today)+'</b></span></div>';
 const queueCard=card('صف انتشار',queueBody);
 const aiRow=(name,x)=>'<div class="br" style="grid-template-columns:130px 1fr"><b>'+name+'</b><span>'+
  (x.ok===false?('در دسترس نیست: '+E(x.error||'خطا')):
   ((x.ready?'آماده':'غیرفعال')+' · تماس '+N(x.calls_used)+' از '+N(x.daily_limit)+' · باقی‌مانده '+N(x.remaining)+
    (x.cooldown_active?' · در دورهٔ انتظار':'')+(x.last_error_code?' · '+E(x.last_error_code):'')))+'</span></div>';
 const aiBody=aiRow('Groq',g)+aiRow('OpenRouter',o);
 return digestCard+eventsCard+statusCard+queueCard+card('هوش مصنوعی',aiBody);
};

/* ---------- کارها ---------- */
const JT=[['queue_intake_dry_run','بررسی آزمایشی ورود به صف'],['ai_health_check','بررسی سلامت AI'],['log_zip','فشرده‌سازی لاگ‌ها'],['d1_backup','بکاپ دیتابیس'],['requeue_stuck','بازگرداندن گیرکرده‌ها']];
const JL=Object.fromEntries(JT.concat([['mob_x_link','لینک X خبر Mob']]));
V.jobs=async()=>{const r=await api('/api/console/jobs?limit=30');
return card('ثبت کار جدید',`<div class="row"><div><label>نوع کار</label><select id="j_t">${opts(JT)}</select></div><button class="btn" data-a="jAdd">ثبت در صف</button><button class="btn g" data-a="reload">↻ تازه‌سازی</button></div><div class="s">فقط رکورد ثبت می‌شود؛ موتور اجرای کارها هنوز وجود ندارد (وضعیت «در انتظار» یعنی اجرا نشده). کار لینک X از «حالت فوری» ساخته می‌شود.</div>`)
+card('',tbl([['شناسه',x=>`<code>${cut(x.id,16)}</code>`],['نوع',x=>E(JL[x.type]||x.type)],['وضعیت',x=>badge(x.status)],['پیشرفت',x=>`<div class="bar" style="min-width:90px"><i data-w="${N(x.progress)}"></i></div>`],['ثبت',x=>fmt(x.created_at)],['خطا',x=>E(x.error||'—')],['',x=>`<button class="btn g sm" data-a="jView" data-id="${E(x.id)}">جزئیات</button>`]],r.items||[]))};
A.jView=async el=>{
const r=await api('/api/console/jobs/'+encodeURIComponent(el.dataset.id)),j=r.job,x=j.result||{};
const row=(k,v)=>'<div class="br" style="grid-template-columns:150px 1fr"><span class="s">'+k+'</span><b style="text-align:right">'+v+'</b></div>';
const eligible=j.type==='mob_x_link'&&j.status==='ready_for_review'&&!!x.item_id;
const actions=eligible?('<div class="row" style="margin-top:14px">'+
 (x.rubika_file_id?'<button class="btn" data-a="jMobEdit" data-id="'+E(j.id)+'">✏️ ویرایش کپشن</button><button class="btn g" data-a="jMobNoCaption" data-id="'+E(j.id)+'">🚫 بدون کپشن</button>':'')+
 '<button class="btn danger" data-a="jMobReject" data-id="'+E(j.id)+'">✖ رد پست</button></div>'):'';
modal('<h3 style="margin-bottom:8px">جزئیات کار</h3>'+
 row('نوع',E(JL[j.type]||j.type))+row('وضعیت',badge(j.status))+row('پیشرفت',N(j.progress)+'٪')+
 row('شناسهٔ پست (۶ رقم آخر)',E(String(x.external_id||'').slice(-6)||'—'))+
 row('رسانه',E(x.media_type||'—'))+row('کپشن',cut(String(x.caption||''),240)||'—')+
 row('پیش‌نمایش در PV',x.preview_sent?'<span class="bd ok">آمادهٔ بررسی</span>':(x.caption_refresh_state==='not_refreshed'?'<span class="bd warn">کپشن تغییر کرده؛ پیش‌نمایش تازه را در PV آماده کن</span>':'—'))+
 row('وضعیت ارسال',E(x.delivery_status||'—'))+row('خطا',E(j.error||x.delivery_error||'—'))+
 '<div class="s" style="margin-top:10px">این سه اقدام فقط روی همین job Mob X اعمال می‌شوند. پس از تغییر کپشن، پیش‌نمایش قبلی نامعتبر می‌شود؛ پیش از تأیید باید پیش‌نمایش تازه را در PV آماده کنی. تأیید و انتشار فقط از PV است؛ وب پیش‌نمایش یا انتشار انجام نمی‌دهد.</div>'+
 actions+
 '<div class="row" style="margin-top:14px"><button class="btn g" data-a="close">بستن</button></div>');
};
A.jMobEdit=async el=>{
 const id=String(el.dataset.id||'');
 const r=await api('/api/console/jobs/'+encodeURIComponent(id));
 const j=r.job||{},x=j.result||{};
 if(j.type!=='mob_x_link'||j.status!=='ready_for_review'||!x.item_id||!x.rubika_file_id)return toast('این کار دیگر برای ویرایش کپشن آماده نیست','bad');
 const caption=String(x.caption||'').replace(/\*\*/g,'');
 modal('<h3 style="margin-bottom:8px">ویرایش کپشن Mob X</h3>'+
  '<label for="j_mob_caption">کپشن همین پست</label><textarea id="j_mob_caption" rows="6" maxlength="4000" style="width:100%;margin-top:8px">'+E(caption)+'</textarea>'+
  '<div class="s">این تغییر فقط روی همین job اعمال می‌شود؛ انتشار از وب انجام نمی‌شود.</div>'+
  '<div class="row" style="margin-top:12px"><button class="btn" data-a="jMobSaveCaption" data-id="'+E(id)+'">ذخیرهٔ کپشن</button><button class="btn g" data-a="close">لغو</button></div>');
};
A.jMobSaveCaption=async el=>{
 const id=String(el.dataset.id||''),field=document.getElementById('j_mob_caption');
 if(!field)return toast('کادر کپشن پیدا نشد','bad');
 const r=await api('/api/console/jobs/'+encodeURIComponent(id)+'/mob-x-review',{method:'POST',body:{action:'edit_caption',caption:field.value}});
 toast(r.unchanged?'این کپشن قبلاً برای همین پست ثبت شده است':'کپشن همین پست ذخیره شد','ok');
 closeModal();await A.jView({dataset:{id}});
};
A.jMobNoCaption=async el=>{
 const id=String(el.dataset.id||'');
 const r=await api('/api/console/jobs/'+encodeURIComponent(id)+'/mob-x-review',{method:'POST',body:{action:'no_caption'}});
 toast(r.unchanged?'متن ثابت از قبل برای همین پست ثبت شده است':'متن ثابت فقط برای همین پست ثبت شد','ok');
 await A.jView({dataset:{id}});
};
A.jMobReject=async el=>{
 const id=String(el.dataset.id||'');
 if(!confirm('این پست Mob X رد شود؟ این اقدام فقط همین job را رد می‌کند و هیچ چیزی منتشر نمی‌کند.'))return;
 const r=await api('/api/console/jobs/'+encodeURIComponent(id)+'/mob-x-review',{method:'POST',body:{action:'reject'}});
 toast(r.unchanged?'این پست قبلاً رد شده است':'پست همین job رد شد و منتشر نخواهد شد','ok');
 await A.jView({dataset:{id}});
};

/* ---------- دیتابیس (رفع باگ data-n) ---------- */
V.d1=async()=>{const t=await api('/api/console/d1/tables');
return card('جدول‌ها',`<div class="chips">${(t.items||[]).map(x=>`<button class="chip" style="cursor:pointer" data-a="dT" data-tbl="${E(x.name)}" title="${E(x.columns.map(c=>c.name).join(', '))}">${E(x.name)}<b>${N(x.row_count).toLocaleString('fa-IR')}</b></button>`).join('')}</div>`)
+card('پرس‌وجو (فقط SELECT)',`<textarea id="d_q" rows="3" dir="ltr" spellcheck="false">SELECT * FROM items ORDER BY discovered_at DESC LIMIT 20</textarea><div class="row" style="margin-top:10px"><button class="btn" data-a="dRun">اجرا</button></div>`)+'<div id="d_r"></div>'};
A.dT=el=>{document.getElementById('d_q').value='SELECT * FROM "'+el.dataset.tbl+'" LIMIT 20'};


/* ---------- فعال‌سازی ربات و مسیر ارتباط ---------- */
let BRIDGE_STATE = null;
const bridgeStatus = async () => {
  BRIDGE_STATE = await api('/api/bridge/status');
  return BRIDGE_STATE;
};
const bridgePhoneStale = state => {
  const seen = state && state.phone_last_seen ? Date.parse(state.phone_last_seen) : NaN;
  return Boolean(state && state.bridge_on && (!Number.isFinite(seen) || Date.now() - seen > 10 * 60 * 1000));
};
V.bridgeBot = async () => {
  const state = await bridgeStatus();
  return card('فعال‌سازی ربات',
    '<div class="s">نوع ربات فعال: <b>ربات اصلی (Bot API)</b>. حالت SelfBot هنوز فعال نیست و در نسخهٔ بعدی بررسی می‌شود.</div>' +
    '<label for="bridge_bot_kind">نوع ربات</label>' +
    '<select id="bridge_bot_kind">' +
      '<option value="api" selected>ربات اصلی (Bot API)</option>' +
      '<option value="self" disabled>SelfBot — به‌زودی</option>' +
    '</select>' +
    '<div class="chips" style="margin-top:12px"><span class="chip">وضعیت: <b>' + (state.bridge_on ? 'Bridge روشن' : 'مسیر مستقیم') + '</b></span>' +
    '<span class="chip">نوع ذخیره‌شده: <b>' + E(state.bot_kind || 'api') + '</b></span></div>' +
    '<div class="row" style="margin-top:12px"><button class="btn" data-a="bridgeBotSave">ذخیرهٔ Bot API</button></div>'
  );
};
A.bridgeBotSave = async () => {
  await api('/api/bridge/config', { method: 'POST', body: { bot_kind: 'api' } });
  toast('ربات اصلی (Bot API) ذخیره شد', 'ok');
  R.go('bridgeBot');
};

V.bridgeRoute = async () => {
  const state = await bridgeStatus();
  const stale = bridgePhoneStale(state);
  const warning = stale
    ? '<div class="card" style="border:1px solid var(--warn);margin-top:12px"><b>⚠ گوشی در دسترس نیست یا بیش از ۱۰ دقیقه خبری از آن نرسیده است.</b><div class="s">Termux و تونل گوشی را بررسی کن؛ تا وصل‌شدن گوشی ممکن است مسیر Bridge پاسخ ندهد.</div></div>'
    : '';
  const secretWarning = state.bridge_on && state.relay_secret_set === false
    ? '<div class="card" style="border:1px solid var(--warn);margin-top:12px"><b>⚠ سکرت PHONE_RELAY_SECRET در Worker تنظیم نشده یا کوتاه‌تر از ۳۲ کاراکتر است؛ درخواست‌ها هنوز مستقیم می‌روند.</b></div>'
    : '';
  const connection = await safe('/api/bridge/connection');
  const q = connection && connection.queue;
  const connectionCard = q ? card('وضعیت ارسال TikTok',
    ((N(q.waiting) || N(q.stopped))
      ? '<div class="card" style="border:1px solid var(--warn);margin-bottom:12px"><b>⚠ بعضی ویدیوها ارسال نشده‌اند.</b><div class="s">موردهای در انتظار خودکار دوباره امتحان می‌شوند. موردهای متوقف‌شده را از «تیک‌تاک - ارسال‌نشده» دوباره بفرست.</div></div>'
      : '') +
    '<div class="chips"><span class="chip">در انتظار تلاش دوباره: <b>' + N(q.waiting) + '</b></span>' +
    '<span class="chip">متوقف‌شده: <b>' + N(q.stopped) + '</b></span></div>' +
    '<div class="s" style="margin-top:12px">آخرین ارسال موفق: ' + E(fmt(q.last_sent_at)) + '<br>' +
    'آخرین خطای ارسال: ' + E(q.last_error || '—') + ' · ' + E(fmt(q.last_error_at)) + '</div>'
  ) : '';
  return card('مسیر ارتباط',
    '<div class="chips">' +
      '<span class="chip">مسیر فعلی: <b>' + (state.bridge_on ? 'Bridge' : 'مستقیم') + '</b></span>' +
      '<span class="chip">حالت ربات: <b>' + E(state.bot_kind || 'api') + '</b></span>' +
    '</div>' +
    '<label for="bridge_url">لینک تونل گوشی</label>' +
    '<input id="bridge_url" dir="ltr" autocomplete="off" spellcheck="false" placeholder="https://نام-تونل.trycloudflare.com" value="' + E(state.bridge_url || '') + '">' +
    '<div class="row" style="margin-top:12px">' +
      '<button class="btn" data-a="bridgeSave">ذخیره</button>' +
      '<button class="btn g" data-a="bridgeTest">آزمایش اتصال</button>' +
    '</div>' +
    '<div class="row" style="margin-top:8px">' +
      '<button class="btn" data-a="bridgeOn">روشن کردن Bridge</button>' +
      '<button class="btn r" data-a="bridgeDirect">خاموش Bridge و بازگشت به مستقیم</button>' +
    '</div>' +
    '<div class="s" style="margin-top:12px">آخرین مشاهدهٔ گوشی: <b>' + E(fmt(state.phone_last_seen)) + '</b><br>' +
    'آخرین آزمایش موفق: ' + E(fmt(state.last_ok)) + '<br>' +
    'آخرین خطای اتصال: ' + E(fmt(state.last_error)) + '</div>' +
    warning + secretWarning
  ) + connectionCard;
};
A.bridgeSave = async () => {
  const url = val('bridge_url').trim();
  if (!url) return toast('لینک تونل را وارد کن', 'bad');
  await api('/api/bridge/config', { method: 'POST', body: { url, bot_kind: 'api' } });
  toast('لینک Bridge ذخیره شد؛ برای تغییر مسیر، Bridge را روشن کن', 'ok');
  R.go('bridgeRoute');
};
async function setBridgeRoute(on) {
  const state = BRIDGE_STATE || await bridgeStatus();
  const entered = val('bridge_url').trim();
  const url = entered || state.bridge_url || '';
  if (on && !url) return toast('اول لینک تونل را ذخیره کن', 'bad');
  const body = { on: Boolean(on), bot_kind: 'api' };
  if (url) body.url = url;
  await api('/api/bridge/config', { method: 'POST', body });
  toast(on ? 'Bridge روشن شد' : 'مسیر به مستقیم برگشت', 'ok');
  R.go('bridgeRoute');
}
A.bridgeOn = () => setBridgeRoute(true);
A.bridgeDirect = () => setBridgeRoute(false);
A.bridgeTest = async () => {
  const result = await api('/api/bridge/test', { method: 'POST', body: {} });
  toast(result.ok ? 'اتصال گوشی موفق بود (' + N(result.ms) + ' ms)' : 'اتصال ناموفق بود؛ وضعیت و لینک را بررسی کن', result.ok ? 'ok' : 'bad');
  R.go('bridgeRoute');
};

V.bridgeHelp = async () => card('راهنمای قطعی IP',
  '<div class="s">این مسیر وقتی به کار می‌آید که روبیکا اتصال از IP خارجی را مسدود کند.</div>' +
  '<ol style="padding-right:22px;margin-top:12px">' +
    '<li>در Termux فرمان یک‌خطی فایل agent/relay/README_FA.md را اجرا کن؛ PHONE_RELAY_SECRET را هم در GitHub Secrets و هم در Cloudflare بگذار؛ لینک trycloudflare را اینجا بچسبان و بعد Bridge را روشن کن.</li>' +
    '<li>صبر کن تا لینک بزرگ <code>https://…trycloudflare.com</code> چاپ شود.</li>' +
    '<li>لینک را کپی کن، در صفحهٔ «مسیر ارتباط» بچسبان و «ذخیره» را بزن.</li>' +
    '<li>بعد «آزمایش اتصال» را بزن؛ اگر موفق بود، «روشن کردن Bridge» را انتخاب کن.</li>' +
  '</ol>' +
  '<div class="card" style="margin-top:14px"><b>مصرف اینترنت</b><div class="s">فایل‌ها برای عبور از گوشی تقریباً دو برابر حجم خودشان داده مصرف می‌کنند (دریافت و ارسال مجدد). سقف روزانهٔ relay به‌طور پیش‌فرض ۳۰۰ مگابایت است؛ روز از نیمه‌شب UTC (ساعت ۰۳:۳۰ تهران) آغاز می‌شود. حجم بدنهٔ درخواست و پاسخ دریافتی در مصرف ثبت می‌شود؛ پیش از ارسال فقط اندازهٔ درخواست با سقف سنجیده می‌شود، پس ممکن است پاسخ همان درخواست باعث عبور ثبت‌شده از سقف شود و درخواست بعدی با ۴۲۹ رد شود. ترافیک getUpdates در این سقف شمرده نمی‌شود.</div></div>' +
  '<div class="card" style="margin-top:10px"><b>بازگشت به اتصال مستقیم</b><div class="s">وقتی روبیکا دوباره اتصال از IP خارجی را پذیرفت، در صفحهٔ «مسیر ارتباط» فقط یک بار «خاموش Bridge و بازگشت به مستقیم» را بزن. از آن لحظه درخواست‌ها مستقیم به Bot API می‌روند.</div></div>'
);

if (!NAV.some(n => n[0] === 'bridgeBot')) NAV.push(['bridgeBot', 'فعال‌سازی ربات', '🤖']);
if (!NAV.some(n => n[0] === 'bridgeRoute')) NAV.push(['bridgeRoute', 'مسیر ارتباط', '⇄']);
if (!NAV.some(n => n[0] === 'bridgeHelp')) NAV.push(['bridgeHelp', 'راهنمای قطعی IP', '⌁']);

/* ---------- ناوبری ---------- */
if(!NAV.some(n=>n[0]==='inst'))NAV.splice(3,0,['inst','حالت فوری','➤']);
if(!NAV.some(n=>n[0]==='report')){const i=NAV.findIndex(n=>n[0]==='jobs');NAV.splice(i>=0?i:NAV.length,0,['report','گزارش','▧'])}
document.getElementById('nav').innerHTML=NAV.map(n=>`<button class="nv" data-id="${n[0]}" data-a="go"><span>${n[2]}</span>${n[1]}</button>`).join('');
R.go(R.cur);
})();
