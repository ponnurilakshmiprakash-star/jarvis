/**
 * JARVIS Cloud: answers the owner's Telegram chat while the laptop is off.
 *
 * Runs free on Google Apps Script in the owner's own Google account. While the laptop is on, the laptop sends a
 * heartbeat every minute and answers Telegram itself. When the heartbeats stop for 3 minutes (shut down, asleep,
 * offline), this script points the Telegram bot at itself and takes over: it finds and sends files from the
 * owner's Google Drive (folders the Google Drive app keeps synced from the laptop), answers quick questions with
 * Gemini, reads today's calendar, and sends the morning briefing and deadline reminders. When the laptop comes
 * back, the laptop takes the bot back.
 *
 * Only the paired owner's chat is answered. Every request must carry the secret key below (the laptop has it).
 */
const KEY = '__JARVIS_CLOUD_KEY__';           // replaced with a random secret when the laptop deploys this
const STALE_SECONDS = 180;                     // no heartbeat for this long = the laptop is off
const MODELS = ['gemini-flash-lite-latest', 'gemini-flash-latest'];
const MAX_SEND_MB = 49;

function props_() { return PropertiesService.getScriptProperties(); }
function prop_(k, d) { const v = props_().getProperty(k); return v === null ? d : v; }

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

// Opening the web app link once in a browser authorises the script (Google asks for permission).
function doGet(e) {
  return HtmlService.createHtmlOutput('<p style="font-family:sans-serif">JARVIS Cloud is ready.</p>');
}

function doPost(e) {
  if (!e || !e.parameter || e.parameter.key !== KEY) {
    return HtmlService.createHtmlOutput('');
  }
  let body = {};
  try { body = JSON.parse((e.postData && e.postData.contents) || '{}'); } catch (err) { body = {}; }
  if (body.type === 'heartbeat') return json_(heartbeat_(body));
  if (body.type === 'setup') return json_(setup_(body));
  if (body.update_id !== undefined) {
    // Telegram: answer with a plain 200 (HtmlService isn't redirected, so Telegram doesn't retry)
    const lock = LockService.getScriptLock();
    if (lock.tryLock(25000)) {
      try { handleUpdate_(body); } catch (err) { console.error(err); } finally { lock.releaseLock(); }
    }
    return HtmlService.createHtmlOutput('ok');
  }
  return json_({ ok: false });
}

// ---------- the laptop ----------
function setup_(b) {
  const p = props_();
  const keep = ['bot_token', 'owner_chat', 'gemini_key', 'city', 'address', 'tz', 'name', 'web_url'];
  keep.forEach(k => { if (b[k] !== undefined && b[k] !== null) p.setProperty(k, String(b[k])); });
  ScriptApp.getProjectTriggers().forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('watchdog').timeBased().everyMinutes(1).create();
  ScriptApp.newTrigger('morning').timeBased().atHour(7).everyDays(1).create();
  ScriptApp.newTrigger('reminders').timeBased().atHour(8).everyDays(1).create();
  p.setProperty('last_heartbeat', String(Date.now()));
  return { ok: true, message: 'set up' };
}

function heartbeat_(b) {
  const p = props_();
  p.setProperty('last_heartbeat', String(b.offline ? 0 : Date.now()));
  if (b.deadlines) p.setProperty('deadlines', JSON.stringify(b.deadlines).slice(0, 8000));
  if (b.laptop) p.setProperty('laptop', String(b.laptop).slice(0, 60));
  if (b.city) p.setProperty('city', String(b.city).slice(0, 80));  // the owner told JARVIS where they live
  if (b.files) p.setProperty('synced', JSON.stringify(b.files).slice(0, 2000));
  const reminded = JSON.parse(prop_('cloud_reminded', '[]'));
  p.setProperty('cloud_reminded', '[]');
  if (b.offline) {  // shutting down: take over right away
    takeOver_();
  } else if (prop_('webhook', '0') === '1') {
    deleteWebhook_();
  }
  return { ok: true, reminded: reminded };
}

function laptopOnline_() {
  return Date.now() - Number(prop_('last_heartbeat', '0')) < STALE_SECONDS * 1000;
}

function watchdog() {
  if (!prop_('bot_token', '')) return;
  if (!laptopOnline_() && prop_('webhook', '0') !== '1') takeOver_();
}

function webUrl_() {
  return prop_('web_url', '') || ScriptApp.getService().getUrl();
}

function takeOver_() {
  const url = webUrl_() + '?key=' + encodeURIComponent(KEY);
  const r = tg_('setWebhook', { url: url, allowed_updates: ['message'], max_connections: 1 });
  if (r && r.ok) props_().setProperty('webhook', '1');
}

function deleteWebhook_() {
  const r = tg_('deleteWebhook', { drop_pending_updates: false });
  if (r && r.ok) props_().setProperty('webhook', '0');
}

// ---------- Telegram ----------
function tg_(method, params, blobKey, blob) {
  const token = prop_('bot_token', '');
  if (!token) return null;
  const url = 'https://api.telegram.org/bot' + token + '/' + method;
  const opts = { method: 'post', muteHttpExceptions: true };
  if (blob) {
    const payload = {};
    Object.keys(params).forEach(k => payload[k] = String(params[k]));
    payload[blobKey] = blob;
    opts.payload = payload;
  } else {
    opts.contentType = 'application/json';
    opts.payload = JSON.stringify(params);
  }
  try { return JSON.parse(UrlFetchApp.fetch(url, opts).getContentText()); } catch (err) { return null; }
}

function say_(text) {
  const chat = prop_('owner_chat', '');
  if (!chat || !text) return;
  for (let i = 0; i < text.length; i += 4000) tg_('sendMessage', { chat_id: chat, text: text.slice(i, i + 4000) });
}

function handleUpdate_(u) {
  const msg = u.message || {};
  const chat = String((msg.chat || {}).id || '');
  if (!chat || chat !== prop_('owner_chat', '')) return;  // only the paired owner
  const last = Number(prop_('last_update', '0'));
  if (u.update_id <= last) return;  // already answered (a retry)
  props_().setProperty('last_update', String(u.update_id));
  const parts = [];
  if (msg.text) {
    if (/^\/start|^\/pair/.test(msg.text)) { say_('Your laptop is off; JARVIS Cloud is answering for now.'); return; }
    parts.push({ text: msg.text });
  } else if (msg.voice) {
    const audio = telegramFile_(msg.voice.file_id);
    if (!audio) { say_("I couldn't download that voice note."); return; }
    parts.push({ text: '(A voice message from the owner: understand it and respond to what they say.)' });
    parts.push({ inlineData: { mimeType: 'audio/ogg', data: Utilities.base64Encode(audio.getBytes()) } });
  } else {
    say_("While your laptop is off I can only read text and voice messages.");
    return;
  }
  tg_('sendChatAction', { chat_id: chat, action: 'typing' });
  let reply;
  try { reply = think_(parts); } catch (err) { console.error(err); reply = "I'm afraid my cloud brain didn't answer just now. Try again in a minute."; }
  say_(reply);
}

function telegramFile_(fileId) {
  const r = tg_('getFile', { file_id: fileId });
  if (!r || !r.ok) return null;
  const url = 'https://api.telegram.org/file/bot' + prop_('bot_token', '') + '/' + r.result.file_path;
  try { return UrlFetchApp.fetch(url).getBlob(); } catch (err) { return null; }
}

// ---------- the cloud brain (Gemini with tools) ----------
const TOOLS = [{ functionDeclarations: [
  { name: 'search_files', description: "Search the owner's Google Drive (files synced from the laptop) by name or contents. Returns numbered results with ids.",
    parameters: { type: 'OBJECT', properties: {
      query: { type: 'STRING', description: 'words in the file name or text; empty with kind=image to list recent photos' },
      kind: { type: 'STRING', description: 'image | pdf | document | sheet | slides | video | any' },
      after: { type: 'STRING', description: 'only files changed on/after this date, YYYY-MM-DD' },
      before: { type: 'STRING', description: 'only files changed before this date, YYYY-MM-DD' } } } },
  { name: 'send_file', description: 'Send a file to the owner on Telegram: id from search_files, or the result number (1 = first) from the last search. Can send several, one call each.',
    parameters: { type: 'OBJECT', properties: { id: { type: 'STRING' }, number: { type: 'INTEGER' } } } },
  { name: 'calendar', description: "The owner's calendar events for a day.",
    parameters: { type: 'OBJECT', properties: { date: { type: 'STRING', description: 'YYYY-MM-DD, default today' } } } },
  { name: 'deadlines', description: "The owner's upcoming deadlines (synced from the laptop).", parameters: { type: 'OBJECT', properties: {} } },
  { name: 'weather', description: 'Current weather and today\'s forecast for a city (default: the owner\'s city).',
    parameters: { type: 'OBJECT', properties: { city: { type: 'STRING' } } } },
  { name: 'laptop_status', description: 'When the laptop was last online.', parameters: { type: 'OBJECT', properties: {} } },
] }];

function system_() {
  const tz = prop_('tz', Session.getScriptTimeZone());
  const now = Utilities.formatDate(new Date(), tz, "EEEE d MMMM yyyy, h:mm a");
  const sir = prop_('address', 'sir');
  const last = cache_('last_results');
  return 'You are J.A.R.V.I.S., the owner\'s personal AI assistant, answering on Telegram from the cloud because ' +
    'their laptop is switched off. Now: ' + now + ' (' + tz + '). Address them as "' + sir + '" occasionally. ' +
    'Style: a composed, understated British AI butler with dry wit; short plain-text replies (no markdown), result first. ' +
    'You can: find and send files and photos from their Google Drive (synced from the laptop), read their calendar, ' +
    'list deadlines, check the weather, and answer general questions from your own knowledge. You cannot control the ' +
    'laptop or reach files that are not synced to Drive; say so briefly if asked. When the owner asks for a file, ' +
    'search, and if one result clearly fits, send it; if several fit, list up to 5 numbered with dates and ask which. ' +
    'The owner is an adult; answer frankly without moralising.' +
    (last ? ' Results of the last search (for "send the second one"): ' + last : '');
}

function cache_(k, v) {
  const c = CacheService.getScriptCache();
  if (v === undefined) return c.get(k);
  c.put(k, v, 21600);
}

function gemini_(contents) {
  const key = prop_('gemini_key', '');
  if (!key) throw new Error('no Gemini key');
  let lastErr;
  for (const model of MODELS) {
    const url = 'https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent?key=' + key;
    const res = UrlFetchApp.fetch(url, { method: 'post', contentType: 'application/json', muteHttpExceptions: true,
      payload: JSON.stringify({ systemInstruction: { parts: [{ text: system_() }] }, contents: contents, tools: TOOLS,
        safetySettings: ['HARASSMENT', 'HATE_SPEECH', 'SEXUALLY_EXPLICIT', 'DANGEROUS_CONTENT'].map(c => (
          { category: 'HARM_CATEGORY_' + c, threshold: 'BLOCK_NONE' })) }) });
    if (res.getResponseCode() === 200) return JSON.parse(res.getContentText());
    lastErr = new Error('Gemini ' + res.getResponseCode());
  }
  throw lastErr;
}

function think_(parts) {
  const history = JSON.parse(cache_('history') || '[]');
  const contents = history.concat([{ role: 'user', parts: parts }]);
  for (let step = 0; step < 6; step++) {
    const out = gemini_(contents);
    const cand = (out.candidates || [])[0];
    if (!cand || !cand.content) return "I'm afraid I couldn't answer that one.";
    contents.push(cand.content);
    const calls = (cand.content.parts || []).filter(p => p.functionCall);
    if (!calls.length) {
      const text = (cand.content.parts || []).map(p => p.text || '').join('').trim() || 'Done.';
      const said = parts.filter(p => p.text).map(p => p.text).join(' ') || '(voice message)';
      const keep = history.concat([{ role: 'user', parts: [{ text: said }] }, { role: 'model', parts: [{ text: text }] }]);
      cache_('history', JSON.stringify(keep.slice(-12)));
      return text;
    }
    const responses = calls.map(c => ({ functionResponse: { name: c.functionCall.name,
      response: { result: runTool_(c.functionCall.name, c.functionCall.args || {}) } } }));
    contents.push({ role: 'user', parts: responses });
  }
  return 'That took more steps than I can manage from the cloud. Try asking more specifically.';
}

function runTool_(name, a) {
  try {
    if (name === 'search_files') return searchFiles_(a.query || '', a.kind || 'any', a.after, a.before);
    if (name === 'send_file') return sendFile_(a.id, a.number);
    if (name === 'calendar') return calendar_(a.date);
    if (name === 'deadlines') return deadlinesText_();
    if (name === 'weather') return weather_(a.city || prop_('city', ''));
    if (name === 'laptop_status') {
      const t = Number(prop_('last_heartbeat', '0'));
      return t ? 'The laptop was last online ' + Utilities.formatDate(new Date(t), prop_('tz', Session.getScriptTimeZone()), 'EEE d MMM, h:mm a') + '.' : 'Unknown.';
    }
  } catch (err) {
    return 'Error: ' + err.message;
  }
  return 'Unknown tool';
}

function q_(s) { return String(s).replace(/\\/g, '\\\\').replace(/'/g, "\\'"); }

function searchFiles_(query, kind, after, before) {
  const terms = ['trashed = false'];
  const words = String(query).split(/\s+/).filter(w => w.length > 1).slice(0, 6);
  words.forEach(w => terms.push("(title contains '" + q_(w) + "' or fullText contains '" + q_(w) + "')"));
  const types = { image: "mimeType contains 'image/'", pdf: "mimeType = 'application/pdf'",
    video: "mimeType contains 'video/'", sheet: "(mimeType contains 'spreadsheet' or mimeType contains 'excel')",
    slides: "(mimeType contains 'presentation' or mimeType contains 'powerpoint')",
    document: "(mimeType contains 'document' or mimeType contains 'word' or mimeType = 'text/plain')" };
  if (types[kind]) terms.push(types[kind]);
  terms.push("mimeType != 'application/vnd.google-apps.folder'");
  if (after) terms.push("modifiedDate >= '" + after + "T00:00:00'");
  if (before) terms.push("modifiedDate < '" + before + "T00:00:00'");
  const it = DriveApp.searchFiles(terms.join(' and '));
  const found = [];
  while (it.hasNext() && found.length < 60) {
    const f = it.next();
    found.push({ id: f.getId(), name: f.getName(), modified: f.getLastUpdated(), size: f.getSize(), type: f.getMimeType() });
  }
  found.sort((x, y) => y.modified - x.modified);
  const top = found.slice(0, 10);
  const tz = prop_('tz', Session.getScriptTimeZone());
  const list = top.map((f, i) => (i + 1) + '. ' + f.name + ' (' + Utilities.formatDate(f.modified, tz, 'd MMM yyyy') +
    ', ' + Math.max(1, Math.round(f.size / 1024)) + ' KB) id=' + f.id);
  cache_('last_results', list.join('; ').slice(0, 3000));
  return list.length ? list.join('\n') + (found.length > 10 ? '\n(' + (found.length - 10) + ' more)' : '') : 'No matching files on Drive.';
}

function sendFile_(id, number) {
  if (!id && number) {
    const m = (cache_('last_results') || '').split('; ')[number - 1];
    const hit = m && m.match(/id=([\w-]+)/);
    if (hit) id = hit[1];
  }
  if (!id) return 'Which file? Search first.';
  const f = DriveApp.getFileById(id);
  const chat = prop_('owner_chat', '');
  if (f.getMimeType().indexOf('application/vnd.google-apps') === 0) {
    return 'That is a Google Docs file; here is its link: ' + f.getUrl() + ' (tell the owner)';
  }
  if (f.getSize() > MAX_SEND_MB * 1024 * 1024) return 'Too big for Telegram; link: ' + f.getUrl() + ' (tell the owner)';
  const blob = f.getBlob().setName(f.getName());
  const photo = f.getMimeType().indexOf('image/') === 0 && f.getSize() < 9 * 1024 * 1024;
  const r = photo ? tg_('sendPhoto', { chat_id: chat, caption: f.getName() }, 'photo', blob)
    : tg_('sendDocument', { chat_id: chat }, 'document', blob);
  return r && r.ok ? 'Sent ' + f.getName() + '.' : 'Telegram refused the file.';
}

function calendar_(date) {
  const tz = prop_('tz', Session.getScriptTimeZone());
  const day = date ? new Date(date + 'T00:00:00') : new Date();
  const start = new Date(day); start.setHours(0, 0, 0, 0);
  const end = new Date(start); end.setDate(end.getDate() + 1);
  const evs = CalendarApp.getDefaultCalendar().getEvents(start, end);
  if (!evs.length) return 'No events.';
  return evs.slice(0, 15).map(e => (e.isAllDayEvent() ? 'All day' : Utilities.formatDate(e.getStartTime(), tz, 'h:mm a')) +
    ': ' + e.getTitle()).join('\n');
}

function deadlinesText_(maxDays) {
  const items = JSON.parse(prop_('deadlines', '[]'));
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const rows = items.filter(i => !i.done).map(i => {
    const due = new Date(i.due.slice(0, 10) + 'T00:00:00');
    return { title: i.title, days: Math.round((due - today) / 86400000), due: i.due, id: i.id };
  }).filter(r => r.days >= 0 && (maxDays === undefined || r.days <= maxDays)).sort((a, b) => a.days - b.days);
  return rows.length ? rows.map(r => r.title + ' — ' + (r.days === 0 ? 'today' : r.days === 1 ? 'tomorrow' : 'in ' + r.days + ' days')).join('\n') : 'No upcoming deadlines.';
}

function weather_(city) {
  if (!city) return 'No city set.';
  const geo = JSON.parse(UrlFetchApp.fetch('https://geocoding-api.open-meteo.com/v1/search?count=1&name=' + encodeURIComponent(city)).getContentText());
  const p = (geo.results || [])[0];
  if (!p) return 'Unknown city.';
  const w = JSON.parse(UrlFetchApp.fetch('https://api.open-meteo.com/v1/forecast?latitude=' + p.latitude + '&longitude=' + p.longitude +
    '&timezone=auto&forecast_days=1&current=temperature_2m,weather_code&daily=temperature_2m_max,precipitation_probability_max').getContentText());
  return p.name + ': ' + Math.round(w.current.temperature_2m) + '°C now (code ' + w.current.weather_code + '), high ' +
    Math.round(w.daily.temperature_2m_max[0]) + '°C, rain chance ' + w.daily.precipitation_probability_max[0] + '%.';
}

// ---------- scheduled (only while the laptop is off; the laptop does these itself when it's on) ----------
function morning() {
  if (laptopOnline_() || !prop_('bot_token', '')) return;
  const sir = prop_('address', 'sir');
  const lines = ['Good morning' + (sir ? ', ' + sir : '') + '. Your laptop is off, so here is the briefing from the cloud.'];
  try { if (prop_('city', '')) lines.push(weather_(prop_('city', ''))); } catch (err) {}
  try { const c = calendar_(); lines.push(c === 'No events.' ? 'Your calendar is clear today.' : 'Today:\n' + c); } catch (err) {}
  const d = deadlinesText_(1);
  if (d !== 'No upcoming deadlines.') lines.push('Due soon:\n' + d);
  say_(lines.join('\n\n'));
}

function reminders() {
  if (laptopOnline_() || !prop_('bot_token', '')) return;
  const items = JSON.parse(prop_('deadlines', '[]'));
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const sent = JSON.parse(prop_('cloud_reminded', '[]'));
  items.filter(i => !i.done).forEach(i => {
    const days = Math.round((new Date(i.due.slice(0, 10) + 'T00:00:00') - today) / 86400000);
    if ([0, 1, 2, 3].indexOf(days) >= 0 && (i.reminded || []).indexOf(days) < 0) {
      say_('⏰ ' + i.title + ' is due ' + (days === 0 ? 'today' : days === 1 ? 'tomorrow' : 'in ' + days + ' days') + '.');
      sent.push([i.id, days]);
    }
  });
  props_().setProperty('cloud_reminded', JSON.stringify(sent.slice(-50)));
}

// Run this once from the editor if Google asks you to authorise the script.
function authorize() {
  DriveApp.getRootFolder();
  CalendarApp.getDefaultCalendar();
  UrlFetchApp.fetch('https://api.telegram.org');
  ScriptApp.getProjectTriggers();
}
