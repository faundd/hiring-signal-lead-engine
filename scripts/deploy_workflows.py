"""Builds the 5 Lead Engine workflows and creates/updates them in n8n.

Why generate workflows from code instead of clicking them together:
  * the workflows are reviewed and versioned in git like any other code,
  * redeploying to another n8n is one command,
  * ids (Airtable tables, credentials, chats) are injected, never hard-coded by hand.

Usage:  python3 scripts/deploy_workflows.py
Exports the deployed JSON to n8n/workflows/ for the repository.
"""
import json
import os
import urllib.request
import uuid
from pathlib import Path

from n8n_api import ROOT, list_all, n8n

API = os.getenv("LEAD_API_URL", "http://host.docker.internal:8000")
BASE = os.environ["AIRTABLE_BASE_ID"]
SENIOR_CHAT = os.environ["TELEGRAM_SENIOR_CHAT_ID"]
JUNIOR_CHAT = os.environ["TELEGRAM_JUNIOR_CHAT_ID"]
ALERT_CHAT = os.getenv("TELEGRAM_ALERT_CHAT_ID") or SENIOR_CHAT
ADZUNA_APP_ID = os.environ["ADZUNA_APP_ID"]
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
PROFILE = os.getenv("LEAD_PROFILE", "recruiting")
MAX_CARDS_PER_GROUP = 10   # per run; protects sales chats from floods and Telegram rate limits

CREDS = json.loads((ROOT / "n8n" / "credentials.local.json").read_text())


def cred(name):
    return {"id": CREDS[name], "name": name}


AIRTABLE = {"airtableTokenApi": cred("Lead Engine · Airtable")}
TELEGRAM = {"telegramApi": cred("Lead Engine · Telegram bot")}
GEMINI = {"httpQueryAuth": cred("Lead Engine · Gemini key")}
ADZUNA = {"httpQueryAuth": cred("Lead Engine · Adzuna key")}


def airtable_table_ids():
    req = urllib.request.Request(
        f"https://api.airtable.com/v0/meta/bases/{BASE}/tables",
        headers={"Authorization": f"Bearer {os.environ['AIRTABLE_TOKEN']}"},
    )
    with urllib.request.urlopen(req) as r:
        return {t["name"]: t["id"] for t in json.load(r)["tables"]}


TABLES = airtable_table_ids()


# ---------------------------------------------------------------- node helpers

class Flow:
    """Collects nodes left-to-right and wires them in a chain."""

    def __init__(self, name):
        self.name = name
        self.nodes, self.connections = [], {}
        self.x = 0

    def add(self, name, type_, version, params, *, creds=None, y=300, after=None, **extra):
        node = {
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.name}/{name}")),
            "name": name,
            "type": type_,
            "typeVersion": version,
            "position": [self.x, y],
            "parameters": params,
        }
        if creds:
            node["credentials"] = creds
        node.update(extra)
        self.nodes.append(node)
        self.x += 260
        for src in ([after] if isinstance(after, str) else after or []):
            self.link(src, name)
        return name

    def link(self, src, dst):
        self.connections.setdefault(src, {"main": [[]]})["main"][0].append(
            {"node": dst, "type": "main", "index": 0})

    def chain(self, *names):
        for a, b in zip(names, names[1:]):
            self.link(a, b)


def code(js):
    return {"jsCode": js.strip()}


def http(method, url, *, body=None, query=None, auth=None, batch_ms=None, timeout_ms=None):
    p = {"method": method, "url": url, "options": {}}
    if timeout_ms:
        p["options"]["timeout"] = timeout_ms
    if auth == "airtable":
        p.update(authentication="predefinedCredentialType", nodeCredentialType="airtableTokenApi")
    elif auth == "query":
        p.update(authentication="genericCredentialType", genericAuthType="httpQueryAuth")
    if body:
        p.update(sendBody=True, specifyBody="json", jsonBody=body)
    if query:
        p.update(sendQuery=True, queryParameters={"parameters": [{"name": k, "value": v} for k, v in query.items()]})
    if batch_ms:
        p["options"]["batching"] = {"batch": {"batchSize": 1, "batchInterval": batch_ms}}
    return p


def airtable_search(table, fields, formula=None):
    p = {
        "operation": "search",
        "base": {"__rl": True, "value": BASE, "mode": "id"},
        "table": {"__rl": True, "value": TABLES[table], "mode": "id"},
        "returnAll": True,
        "options": {"fields": fields},
    }
    if formula:
        p["filterByFormula"] = formula
    return p


RETRY = {"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 5000}
HTTP_V, CODE_V, AIRTABLE_V, TG_V = 4.2, 2, 2.1, 1.2
# Every AI call goes through the Python AI gateway: retries + fallback models (api/app/ai.py)
AI_URL = f"{API}/ai/generate"
AI_RETRY = {"retryOnFail": True, "maxTries": 2, "waitBetweenTries": 5000}


# ------------------------------------------------------------ 5. error alerts

def error_alerts():
    f = Flow("Lead Engine · 5 Error alerts")
    f.add("On workflow error", "n8n-nodes-base.errorTrigger", 1, {})
    f.add("Telegram: alert admin", "n8n-nodes-base.telegram", TG_V, {
        "chatId": ALERT_CHAT,
        "text": "=⚠️ Lead Engine: ошибка в «{{ $json.workflow.name }}»\n"
                "Узел: {{ $json.execution.lastNodeExecuted }}\n"
                "Ошибка: {{ $json.execution.error.message }}\n"
                "{{ $json.execution.url }}",
        "additionalFields": {"appendAttribution": False},
    }, creds=TELEGRAM, after="On workflow error")
    return f


# ------------------------------------------------------------ 3. process leads

AI_PROMPT_JS = r"""
// Short summary + one talking point for every lead that goes to sales.
// The AI only writes text; it does not decide the score (Python does).
const input = $('Start').first().json;
const leads = $json.leads.filter(l => l.tier === 'senior' || l.tier === 'junior');
const brief = leads.map(l => ({
  key: l.dedupe_key, company: l.company, titles: l.titles, location: l.location,
  salary_per_year: l.annual_salary, open_positions: l.open_positions,
  times_seen: l.times_seen, reasons: l.reasons, language: l.language,
  text: (l.raw_text || l.description || '').slice(0, 1200),
}));
const prompt = `You help the sales team of a business with profile "${input.profile}".
For every company below write, in Russian:
- summary: 1-2 sentences: who they are, whom they hire, on what terms.
- talking_point: one concrete opening line for the first call, based on the facts;
  if the company's language is "en", write the talking_point in English (an English-speaking rep will call)
  (e.g. they re-post the same vacancy again and again, need several people, it is urgent).
Do not invent facts that are not in the data. Return a JSON array of {key, summary, talking_point}.
If the list is empty, return [].
Companies:
${JSON.stringify(brief)}`;
return [{ json: { count: brief.length, body: {
  contents: [{ role: 'user', parts: [{ text: prompt }] }],
  generationConfig: {
    temperature: 0.3,
    responseMimeType: 'application/json',
    responseSchema: { type: 'ARRAY', items: { type: 'OBJECT',
      properties: { key: { type: 'STRING' }, summary: { type: 'STRING' }, talking_point: { type: 'STRING' } },
      required: ['key', 'summary', 'talking_point'] } },
  },
} } }];
"""

HISTORY_JS = r"""
// CRM history: how many posts we already have for each company, its record id,
// and the links/channels collected so far (new ones are appended, never lost).
const input = $('Start').first().json;
const history = {};
const records = {};
for (const item of $input.all()) {
  const r = item.json;
  const f = r.fields ?? r;
  const key = f['Dedupe key'];
  if (!key) continue; // empty item when the CRM is still empty
  const lines = (v) => String(v || '').split('\n').map(x => x.trim()).filter(Boolean);
  const urls = lines(f['Post URLs']);
  history[key] = urls.length || f['Times seen'] || 1;
  records[key] = { id: r.id, status: f['Status'] ?? null, urls, channels: lines(f['Channels']) };
}
return [{ json: { request: { profile: input.profile, leads: input.leads, history }, records } }];
"""

CRM_WRITES_JS = r"""
// Turns scored leads into Airtable requests (max 10 records per request = Airtable limit).
// New company -> create with Status "New". Known company -> update, but never touch
// Status / Assigned to: that is the sales rep's data.
const input = $('Start').first().json;
const all = $('Score leads (Python API)').first().json.leads;
const scored = all.filter(l => l.tier !== 'no_contact'); // no phone/Telegram/email -> not a lead
const records = $('Prepare scoring request').first().json.records;
const now = new Date().toISOString();

let notes = {}, aiError = null;
try {
  const g = $('AI: summary & talking point').first().json;
  if (g.error) throw new Error(typeof g.error === 'string' ? g.error : JSON.stringify(g.error).slice(0, 300));
  const text = g.candidates?.[0]?.content?.parts?.[0]?.text ?? '[]';
  for (const n of JSON.parse(text)) notes[n.key] = n;
} catch (e) { aiError = 'AI summary: ' + e.message; }

const merge = (a, b) => [...new Set([...(a || []), ...(b || [])])].filter(Boolean);
const channelName = (s) => String(s).replace(/^telegram:/, '');
const fields = (l) => {
  const old = records[l.dedupe_key] || {};
  const urls = merge(old.urls, l.source_urls);
  const channels = merge(old.channels, (l.sources || [l.source]).map(channelName));
  return {
  'Post URLs': urls.join('\n'),
  'Channels': channels.join('\n'),
  'Posts count': urls.length || 1,
  'Channels count': channels.length || 1,
  'Company': l.company || l.titles[0] || 'Unknown',
  'Dedupe key': l.dedupe_key,
  'Tier': l.tier,
  'Score': l.score,
  'Matched role': l.matched_role || '',
  'Titles': [...new Set(l.titles)].join('\n'),
  'Open positions': l.open_positions,
  'Annual salary': l.annual_salary,
  'Location': l.location || '',
  'Source': l.source,
  'Source URL': l.source_url || null,
  'Original text': (l.raw_text || l.description || '').slice(0, 5000),
  'Last seen': now,
  'Times seen': Math.max(l.times_seen, urls.length),
  'Phone': l.contact_phone || null,
  'Telegram': l.contact_telegram || '',
  'Email': l.contact_email || null,
  'Website': l.website || null,
  'Score breakdown': Object.entries(l.breakdown).map(([k, v]) => `${k} ${v}`).join(' · '),
  'Reasons': l.reasons.join('\n'),
  'AI summary': notes[l.dedupe_key]?.summary || '',
  'Talking point': notes[l.dedupe_key]?.talking_point || '',
  'Profile': input.profile,
  'Language': l.language || 'ru',
  };
};

const creates = scored.filter(l => !records[l.dedupe_key])
  .map(l => ({ fields: { ...fields(l), 'Status': 'New', 'First seen': now } }));
const updates = scored.filter(l => records[l.dedupe_key])
  .map(l => ({ id: records[l.dedupe_key].id, fields: fields(l) }));
const keyByUrl = {};
for (const l of all) for (const u of l.source_urls || []) keyByUrl[u] = l.dedupe_key;
const posts = input.posts.map(p => ({ fields: {
  'URL': p.url, 'Source': p.source, 'Seen at': now, 'Type': p.type, 'Lead key': keyByUrl[p.url] || '' } }));

const chunk = (arr) => { const out = []; for (let i = 0; i < arr.length; i += 10) out.push(arr.slice(i, i + 10)); return out; };
const count = (tier) => scored.filter(l => l.tier === tier).length;
const errors = [...(input.errors || []), aiError].filter(Boolean);

const items = [
  ...chunk(creates).map(r => ({ kind: 'leads-create', method: 'POST', table: 'Leads', body: { records: r, typecast: true } })),
  ...chunk(updates).map(r => ({ kind: 'leads-update', method: 'PATCH', table: 'Leads', body: { records: r, typecast: true } })),
  ...chunk(posts).map(r => ({ kind: 'posts', method: 'POST', table: 'Posts', body: { records: r, typecast: true } })),
  { kind: 'run', method: 'POST', table: 'Runs', body: { typecast: true, records: [{ fields: {
    'Run': `${now.slice(0, 16).replace('T', ' ')} · ${input.source}`,
    'Started at': input.started_at || now,
    'Source': input.source,
    'Posts fetched': input.stats?.posts_fetched ?? 0,
    'New posts': input.stats?.new_posts ?? 0,
    'Job posts': input.stats?.job_posts ?? 0,
    'Agencies': input.stats?.agencies ?? 0,
    'Leads created': creates.length,
    'Leads updated': updates.length,
    'Senior': count('senior'), 'Junior': count('junior'), 'Archived': count('archive'),
    'Without contact': all.length - scored.length,
    'Errors': errors.join('\n'),
  } }] } },
];
return items.map(json => ({ json }));
"""

CARDS_JS = r"""
// Builds Telegram cards for leads that need a sales rep:
//  * new companies (not archived),
//  * known companies that re-posted and nobody has taken yet ("New" status).
const scored = $('Score leads (Python API)').first().json.leads;
const known = $('Prepare scoring request').first().json.records;
const requests = $('Prepare CRM writes').all();
const SENIOR = 'SENIOR_CHAT', JUNIOR = 'JUNIOR_CHAT', MAX = MAX_CARDS;

const saved = {}; // dedupe key -> Airtable record (id + fields) returned by the write
$input.all().forEach((resp, i) => {
  if (!requests[i]?.json.kind.startsWith('leads')) return;
  for (const rec of resp.json.records || []) saved[rec.fields['Dedupe key']] = rec;
});

const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const money = (n) => n ? `~$${Math.round(n).toLocaleString('en-US')}/год` : 'зарплата не указана';

const cards = { senior: [], junior: [] };
for (const l of scored) {   // already sorted by score, best first
  if (l.tier !== 'senior' && l.tier !== 'junior') continue;
  const rec = saved[l.dedupe_key];
  if (!rec) continue;
  const old = known[l.dedupe_key];
  if (old && !['New', null].includes(old.status)) continue; // someone already works on it
  const f = rec.fields;
  const urls = String(f['Post URLs'] || '').split('\n').filter(Boolean);
  const chans = String(f['Channels'] || '').split('\n').filter(Boolean);
  const contacts = [
    l.contact_phone && `📞 ${esc(l.contact_phone)}`,
    l.contact_telegram && `✈️ ${esc(l.contact_telegram)}`,
    l.contact_email && `✉️ ${esc(l.contact_email)}`,
    l.website && `🌐 ${esc(l.website)}`,
  ].filter(Boolean).join('  ');
  const lines = [
    `${l.tier === 'senior' ? '🔥' : '🟡'} <b>${l.score}/100 · ${l.tier === 'senior' ? 'Senior' : 'Junior'}${l.language === 'en' ? ' · EN' : ''}</b>`,
    urls.length > 1 ? `🔁 Публикаций: ${urls.length} · каналов: ${chans.length} — бесплатный найм не работает` : null,
    `<b>${esc(f['Company'])}</b> — ${esc(l.matched_role)} × ${l.open_positions}`,
    `📍 ${esc(l.location || 'локация не указана')} · 💰 ${money(l.annual_salary)}`,
    contacts,
    f['AI summary'] ? `\n🧠 ${esc(f['AI summary'])}` : null,
    f['Talking point'] ? `💬 <i>${esc(f['Talking point'])}</i>` : null,
    `\n📊 ${esc(f['Score breakdown'])}`,
    urls.length
      ? `🔗 ${urls.slice(0, 8).map((u, i) => `<a href="${esc(u)}">${i + 1}</a>`).join(' · ')}` +
        `${urls.length > 8 ? ` +${urls.length - 8}` : ''} (${esc(chans.join(', '))})`
      : `🔗 ${esc(l.source)}`,
  ].filter(x => x !== null);
  cards[l.tier].push({ chat_id: l.tier === 'senior' ? SENIOR : JUNIOR, record_id: rec.id, text: lines.join('\n') });
}
return [...cards.senior.slice(0, MAX), ...cards.junior.slice(0, MAX)].map(json => ({ json }));
"""


RUN_ERRORS_JS = r"""
const run = $('Prepare CRM writes').all().find(i => i.json.kind === 'run').json.body.records[0].fields;
if (!run['Errors']) return [];
return [{ json: { text: `⚠️ Lead Engine: прогон «${run['Run']}» завершён с ошибками:\n${run['Errors'].slice(0, 3000)}` } }];
"""


def process_leads():
    f = Flow("Lead Engine · 3 Process leads")
    f.add("Start", "n8n-nodes-base.executeWorkflowTrigger", 1.1, {"inputSource": "passthrough"})
    f.add("Read CRM history", "n8n-nodes-base.airtable", AIRTABLE_V,
          airtable_search("Leads", ["Dedupe key", "Times seen", "Status", "Post URLs", "Channels"]),
          creds=AIRTABLE, after="Start", alwaysOutputData=True, **RETRY)
    f.add("Prepare scoring request", "n8n-nodes-base.code", CODE_V, code(HISTORY_JS), after="Read CRM history")
    f.add("Score leads (Python API)", "n8n-nodes-base.httpRequest", HTTP_V,
          http("POST", f"{API}/score", body="={{ JSON.stringify($json.request) }}"),
          after="Prepare scoring request", **RETRY)
    f.add("Prepare AI request", "n8n-nodes-base.code", CODE_V, code(AI_PROMPT_JS), after="Score leads (Python API)")
    f.add("AI: summary & talking point", "n8n-nodes-base.httpRequest", HTTP_V,
          http("POST", AI_URL, body="={{ JSON.stringify($json.body) }}", timeout_ms=240000),
          after="Prepare AI request", onError="continueRegularOutput", **AI_RETRY)
    f.add("Prepare CRM writes", "n8n-nodes-base.code", CODE_V, code(CRM_WRITES_JS),
          after="AI: summary & talking point")
    f.add("Airtable: write records", "n8n-nodes-base.httpRequest", HTTP_V,
          http("={{ $json.method }}", f"=https://api.airtable.com/v0/{BASE}/{{{{ $json.table }}}}",
               body="={{ JSON.stringify($json.body) }}", auth="airtable", batch_ms=250),
          creds=AIRTABLE, after="Prepare CRM writes", **RETRY)
    cards = (CARDS_JS.replace("'SENIOR_CHAT'", f"'{SENIOR_CHAT}'")
             .replace("'JUNIOR_CHAT'", f"'{JUNIOR_CHAT}'")
             .replace("MAX_CARDS", str(MAX_CARDS_PER_GROUP)))
    f.add("Prepare Telegram cards", "n8n-nodes-base.code", CODE_V, code(cards), after="Airtable: write records")
    f.add("Telegram: send card to sales group", "n8n-nodes-base.telegram", TG_V, {
        "chatId": "={{ $json.chat_id }}",
        "text": "={{ $json.text }}",
        "replyMarkup": "inlineKeyboard",
        "inlineKeyboard": {"rows": [{"row": {"buttons": [
            {"text": "✅ Беру", "additionalFields": {"callback_data": "=take:{{ $json.record_id }}"}},
            {"text": "❌ Не подходит", "additionalFields": {"callback_data": "=skip:{{ $json.record_id }}"}},
        ]}}]},
        "additionalFields": {"appendAttribution": False, "parse_mode": "HTML", "disable_web_page_preview": True},
    }, creds=TELEGRAM, after="Prepare Telegram cards", **RETRY)
    # A run can "succeed" while a source or the AI failed partially: tell the admin.
    f.x -= 520
    f.add("Run had errors?", "n8n-nodes-base.code", CODE_V, code(RUN_ERRORS_JS), y=500,
          after="Airtable: write records")
    f.add("Telegram: alert admin", "n8n-nodes-base.telegram", TG_V, {
        "chatId": ALERT_CHAT, "text": "={{ $json.text }}",
        "additionalFields": {"appendAttribution": False},
    }, creds=TELEGRAM, y=500, after="Run had errors?", onError="continueRegularOutput")
    return f


# ------------------------------------------------------- 1. collect: telegram

TG_BATCH_JS = r"""
// Drops posts we already processed (Posts table), then packs the rest
// into batches of 10 for one AI call each (fewer calls = cheaper, fewer rate limits).
const src = $('Fetch fresh posts (Python API)').first().json;
const seen = new Set($input.all().map(i => (i.json.fields ?? i.json).URL).filter(Boolean));
const fresh = src.posts.filter(p => !seen.has(p.url));
if (!fresh.length) return [];

const instructions = `You read job-board posts from Telegram channels for Russian-speaking
immigrants in the USA. For EVERY post return an object with:
- url: copy from input
- type: "job" (a business hiring for itself), "agency" (staffing agency / recruiter /
  digest of many vacancies / job board advertising itself), "ad" (advertising a product or
  service to businesses), "housing" (rooms, apartments), "service" (someone offering
  their own services), "other"
For type "job" also fill (null when unknown, never invent):
- company: business name
- title: job title normalized in ENGLISH, e.g. "CDL truck driver", "Diesel mechanic"
- location: "City, ST"
- salary_min, salary_max: numbers only
- salary_period: hour | day | week | month | year | mile  (cents per mile -> mile, e.g. 0.57)
- phone, telegram (@handle), email, website
- open_positions: integer, 1 if not stated
Return a JSON array in the same order as the input.`;

const schema = { type: 'ARRAY', items: { type: 'OBJECT', properties: {
  url: { type: 'STRING' }, type: { type: 'STRING', enum: ['job', 'agency', 'ad', 'housing', 'service', 'other'] },
  company: { type: 'STRING', nullable: true }, title: { type: 'STRING', nullable: true },
  location: { type: 'STRING', nullable: true },
  salary_min: { type: 'NUMBER', nullable: true }, salary_max: { type: 'NUMBER', nullable: true },
  salary_period: { type: 'STRING', nullable: true },
  phone: { type: 'STRING', nullable: true }, telegram: { type: 'STRING', nullable: true },
  email: { type: 'STRING', nullable: true }, website: { type: 'STRING', nullable: true },
  open_positions: { type: 'INTEGER', nullable: true },
}, required: ['url', 'type'] } };

const batches = [];
for (let i = 0; i < fresh.length; i += 10) batches.push(fresh.slice(i, i + 10));
return batches.map(posts => ({ json: { posts, body: {
  contents: [{ role: 'user', parts: [{ text: instructions + '\n\nPosts:\n' +
    JSON.stringify(posts.map(p => ({ url: p.url, text: p.text.slice(0, 2000) }))) }] }],
  generationConfig: { temperature: 0, responseMimeType: 'application/json', responseSchema: schema },
} } }));
"""

TG_LEADS_JS = r"""
// AI answers -> leads in the common format + a log of every post (with its type).
// If an AI batch failed, its posts are NOT logged, so the next run retries them.
const fetched = $('Fetch fresh posts (Python API)').first().json;
const batches = $('Keep new posts, batch for AI').all();
const leads = [], posts = [], errors = fetched.errors.map(e => `Channel ${e.channel}: ${e.error}`);
let jobs = 0, agencies = 0;

$input.all().forEach((resp, i) => {
  const batch = batches[i].json.posts;
  let parsed;
  try { parsed = JSON.parse(resp.json.candidates[0].content.parts[0].text); }
  catch (e) { errors.push(`AI batch ${i + 1}: ${resp.json.error?.message || e.message}`); return; }
  const byUrl = Object.fromEntries(parsed.map(p => [p.url, p]));
  for (const post of batch) {
    const x = byUrl[post.url] || { type: 'other' };
    const source = 'telegram:@' + post.channel;
    if (x.type === 'job') {
      jobs++;
      leads.push({
        source, source_url: post.url, raw_text: post.text, posted_at: post.posted_at,
        company: x.company || null, title: x.title || 'Unknown role', description: '',
        location: x.location || null,
        salary_min: x.salary_min ?? null, salary_max: x.salary_max ?? null,
        salary_period: x.salary_period || 'year',
        contact_phone: x.phone || null, contact_telegram: x.telegram || null,
        contact_email: x.email || null, website: x.website || null,
        open_positions: Math.max(1, x.open_positions || 1),
      });
    }
    if (x.type === 'agency') agencies++;
    posts.push({ url: post.url, source, type: x.type });
  }
});

return [{ json: {
  source: 'telegram', profile: 'PROFILE', started_at: $execution.startedAt ?? new Date().toISOString(),
  leads, posts, errors,
  stats: { posts_fetched: fetched.posts.length, new_posts: posts.length, job_posts: jobs, agencies },
} }];
"""

SEEN_FORMULA = "IS_AFTER({Seen at}, DATEADD(NOW(), -7, 'days'))"


def collect_telegram(process_id):
    f = Flow("Lead Engine · 1 Collect Telegram")
    f.add("Every 2 hours", "n8n-nodes-base.scheduleTrigger", 1.2,
          {"rule": {"interval": [{"field": "hours", "hoursInterval": 2}]}}, y=200)
    f.x -= 260
    f.add("Run from dashboard", "n8n-nodes-base.webhook", 2,
          {"httpMethod": "POST", "path": "lead-engine/telegram", "responseMode": "onReceived", "options": {}},
          y=420, webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, "lead-engine/telegram")))
    f.add("Fetch fresh posts (Python API)", "n8n-nodes-base.httpRequest", HTTP_V,
          http("GET", f"{API}/sources/telegram", query={"profile": PROFILE, "hours": "48"}),
          after=["Every 2 hours", "Run from dashboard"], **RETRY)
    f.add("Read already seen posts", "n8n-nodes-base.airtable", AIRTABLE_V,
          airtable_search("Posts", ["URL"], SEEN_FORMULA),
          creds=AIRTABLE, after="Fetch fresh posts (Python API)", alwaysOutputData=True, **RETRY)
    f.add("Keep new posts, batch for AI", "n8n-nodes-base.code", CODE_V, code(TG_BATCH_JS),
          after="Read already seen posts")
    f.add("AI: classify & extract", "n8n-nodes-base.httpRequest", HTTP_V,
          http("POST", AI_URL, body="={{ JSON.stringify($json.body) }}", batch_ms=4000, timeout_ms=240000),
          after="Keep new posts, batch for AI", onError="continueRegularOutput", **AI_RETRY)
    f.add("Posts → leads", "n8n-nodes-base.code", CODE_V,
          code(TG_LEADS_JS.replace("'PROFILE'", f"'{PROFILE}'")), after="AI: classify & extract")
    f.add("Process leads", "n8n-nodes-base.executeWorkflow", 1.2, {
        "workflowId": {"__rl": True, "value": process_id, "mode": "id"},
        "options": {"waitForSubWorkflow": True},
    }, after="Posts → leads")
    return f


# --------------------------------------------------------- 2. collect: adzuna

ADZUNA_QUERIES_JS = r"""
// One Adzuna search per role of the profile (roles live in profiles/<name>.yaml).
return $json.roles.filter(r => r.search_query).map(r => ({ json: { query: r.search_query, role: r.name } }));
"""

ADZUNA_LEADS_JS = r"""
// Adzuna vacancies -> leads in the common format. Skips vacancies we already processed.
const seen = new Set($input.all().map(i => (i.json.fields ?? i.json).URL).filter(Boolean));
const strip = (s) => String(s ?? '').replace(/<[^>]+>/g, '').trim();
const leads = [], posts = [], now = new Set();
let fetched = 0;
for (const resp of $('Adzuna: search vacancies').all()) {
  for (const j of resp.json.results || []) {
    fetched++;
    const url = `https://www.adzuna.com/details/${j.id}`;
    if (seen.has(url) || now.has(url)) continue;
    now.add(url);
    const predicted = String(j.salary_is_predicted) === '1'; // Adzuna's own estimate: not a fact
    leads.push({
      source: 'adzuna', source_url: j.redirect_url || url, raw_text: null,
      company: strip(j.company?.display_name) || null, title: strip(j.title),
      description: strip(j.description), location: j.location?.display_name || null,
      salary_min: predicted ? null : (j.salary_min ?? null), salary_max: predicted ? null : (j.salary_max ?? null),
      salary_period: 'year', posted_at: j.created, open_positions: 1,
    });
    posts.push({ url, source: 'adzuna', type: 'job' });
  }
}
if (!posts.length) return [];
return [{ json: {
  source: 'adzuna', profile: 'PROFILE', started_at: $execution.startedAt ?? new Date().toISOString(),
  leads, posts, errors: [],
  stats: { posts_fetched: fetched, new_posts: posts.length, job_posts: posts.length, agencies: 0 },
} }];
"""


def collect_adzuna(process_id):
    f = Flow("Lead Engine · 2 Collect Adzuna")
    # Schedule is OFF: Adzuna gives no phone/email, so with "no contact = not a lead" it
    # produces 0 leads. Kept as a ready connector for a paid contact-enrichment step.
    f.add("Every day at 08:00", "n8n-nodes-base.scheduleTrigger", 1.2,
          {"rule": {"interval": [{"field": "days", "daysInterval": 1, "triggerAtHour": 8}]}}, y=200,
          disabled=True, notes="Off: Adzuna has no contacts. Turn on together with contact enrichment.")
    f.x -= 260
    f.add("Run from dashboard", "n8n-nodes-base.webhook", 2,
          {"httpMethod": "POST", "path": "lead-engine/adzuna", "responseMode": "onReceived", "options": {}},
          y=420, webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, "lead-engine/adzuna")))
    f.add("Load profile (Python API)", "n8n-nodes-base.httpRequest", HTTP_V,
          http("GET", f"{API}/profiles/{PROFILE}"), after=["Every day at 08:00", "Run from dashboard"], **RETRY)
    f.add("Build search queries", "n8n-nodes-base.code", CODE_V, code(ADZUNA_QUERIES_JS),
          after="Load profile (Python API)")
    f.add("Adzuna: search vacancies", "n8n-nodes-base.httpRequest", HTTP_V,
          http("GET", "https://api.adzuna.com/v1/api/jobs/us/search/1", auth="query", batch_ms=1000, query={
              "app_id": ADZUNA_APP_ID, "what": "={{ $json.query }}", "results_per_page": "50",
              "max_days_old": "1", "sort_by": "date", "content-type": "application/json"}),
          creds=ADZUNA, after="Build search queries", **RETRY)
    f.add("Read already seen posts", "n8n-nodes-base.airtable", AIRTABLE_V,
          airtable_search("Posts", ["URL"], SEEN_FORMULA),
          creds=AIRTABLE, after="Adzuna: search vacancies", alwaysOutputData=True, executeOnce=True, **RETRY)
    f.add("Vacancies → leads", "n8n-nodes-base.code", CODE_V,
          code(ADZUNA_LEADS_JS.replace("'PROFILE'", f"'{PROFILE}'")), after="Read already seen posts")
    f.add("Process leads", "n8n-nodes-base.executeWorkflow", 1.2, {
        "workflowId": {"__rl": True, "value": process_id, "mode": "id"},
        "options": {"waitForSubWorkflow": True},
    }, after="Vacancies → leads")
    return f


# -------------------------------------------------------- 4. sales buttons

def sales_buttons():
    f = Flow("Lead Engine · 4 Sales buttons")
    f.add("Every minute", "n8n-nodes-base.scheduleTrigger", 1.2,
          {"rule": {"interval": [{"field": "minutes", "minutesInterval": 1}]}})
    f.add("Get button presses (Python API)", "n8n-nodes-base.httpRequest", HTTP_V,
          http("GET", f"{API}/telegram/button-presses"), after="Every minute")
    f.add("One item per press", "n8n-nodes-base.code", CODE_V,
          code("return $json.presses.map(p => ({ json: p }));"), after="Get button presses (Python API)")
    f.add("Airtable: update lead", "n8n-nodes-base.httpRequest", HTTP_V,
          http("PATCH", f"=https://api.airtable.com/v0/{BASE}/Leads/{{{{ $json.record_id }}}}", auth="airtable",
               body="={{ JSON.stringify({ typecast: true, fields: { 'Status': $json.action === 'take' ? 'In progress' : 'Not relevant', 'Assigned to': $json.user } }) }}"),
          creds=AIRTABLE, after="One item per press", **RETRY)
    f.add("Telegram: mark the card", "n8n-nodes-base.telegram", TG_V, {
        "operation": "editMessageText",
        "chatId": "={{ $('One item per press').item.json.chat_id }}",
        "messageId": "={{ $('One item per press').item.json.message_id }}",
        "text": "={{ $('One item per press').item.json.message_text }}\n\n"
                "{{ $('One item per press').item.json.action === 'take' ? '✅ Взял в работу: ' : '❌ Не подходит, отметил ' }}"
                "{{ $('One item per press').item.json.user }}",
        "additionalFields": {},
    }, creds=TELEGRAM, after="Airtable: update lead", onError="continueRegularOutput")
    f.add("Telegram: answer the button", "n8n-nodes-base.telegram", TG_V, {
        "resource": "callback",
        "queryId": "={{ $('One item per press').item.json.query_id }}",
        "additionalFields": {"text": "={{ $('One item per press').item.json.action === 'take' ? 'Лид закреплён за тобой' : 'Отмечено' }}"},
    }, creds=TELEGRAM, after="Telegram: mark the card", onError="continueRegularOutput")
    return f



# --------------------------------------------------------- 6. daily report

TODAY_KYIV = "DATETIME_FORMAT(SET_TIMEZONE({%s}, 'Europe/Kyiv'), 'YYYY-MM-DD') = DATETIME_FORMAT(SET_TIMEZONE(NOW(), 'Europe/Kyiv'), 'YYYY-MM-DD')"

REPORT_JS = r"""
// Compares today's REAL result with the daily target from the profile.
// If the target is missed, it says so and explains why with the real funnel numbers.
// Nothing here can create a lead: leads only come from real posts.
const profile = $('Load profile (Python API)').first().json;
const target = profile.daily_target || 0;
const runs = $('Read today runs').all().map(i => i.json.fields ?? i.json).filter(r => r['Run']);
const leads = $('Read today leads').all().map(i => i.json.fields ?? i.json).filter(l => l['Dedupe key']);
const sum = (k) => runs.reduce((a, r) => a + (r[k] || 0), 0);
// leads handed out from the archive are not "found today": they must not inflate the result
const found = leads.filter(l => (l['Tier'] === 'senior' || l['Tier'] === 'junior') && !l['Sent from archive']);
const senior = found.filter(l => l['Tier'] === 'senior').length;
const f = { newPosts: sum('New posts'), jobs: sum('Job posts'), agencies: sum('Agencies'),
            noContact: sum('Without contact'), archived: sum('Archived'), repeats: sum('Leads updated') };
const errorRuns = runs.filter(r => r['Errors']).length;
const date = new Date().toLocaleDateString('ru-RU', { timeZone: 'Europe/Kyiv' });

let verdict, archiveCount = 0;
if (!runs.length) {
  verdict = '⚠️ Сегодня не было ни одного запуска сбора. Проверь, что n8n и Python-сервис работают.';
} else if (found.length >= target) {
  verdict = `✅ Цель выполнена: ${found.length} из ${target} новых уникальных лидов.`;
} else {
  const why = [];
  if (f.newPosts < target * 3) why.push(`мало новых публикаций в источниках: ${f.newPosts} за день — каналов недостаточно для такой цели`);
  if (f.noContact) why.push(`${f.noContact} вакансий без телефона / Telegram / email — это не лиды`);
  if (f.archived) why.push(`${f.archived} компаний не подходят под профиль (роль, корпорация, агентство)`);
  if (f.agencies) why.push(`${f.agencies} постов от агентств-конкурентов`);
  if (f.repeats) why.push(`${f.repeats} публикаций — повторы уже известных компаний`);
  if (errorRuns) why.push(`технические ошибки в ${errorRuns} запусках (подробности в таблице Runs)`);
  verdict = `⚠️ Цель НЕ выполнена: найдено ${found.length} из ${target} новых уникальных лидов.\n` +
    `Почему (по фактическим данным за день):\n• ${why.join('\n• ') || 'новых подходящих вакансий сегодня просто не было'}\n\n` +
    `Система не придумывает лиды: каждый лид — реальная публикация со ссылкой. ` +
    `Чтобы добрать цель: подключить новые источники (служебный Telegram-аккаунт для открытых групп) или платный поиск контактов.`;
  if (profile.archive_autofill) {
    archiveCount = target - found.length;
    verdict += `\n\n📦 Добор из архива: до ${archiveCount} лидов отправлено джунам. Это реальные компании с контактами, просто с низкой оценкой.`;
  }
}
const text = [
  `📊 Lead Engine · отчёт за ${date} (профиль: ${profile.name})`, '', verdict, '',
  'Воронка за день:',
  `📥 новых публикаций: ${f.newPosts}`,
  `💼 из них вакансий работодателей: ${f.jobs}`,
  `🏢 агентства-конкуренты: ${f.agencies}`,
  `📭 без контакта (не сохранены): ${f.noContact}`,
  `🗄 не наш профиль (архив): ${f.archived}`,
  `🔁 повторы известных компаний: ${f.repeats}`,
  `🎯 новые лиды: ${found.length} (Senior ${senior} / Junior ${found.length - senior})`,
  `⚙️ запусков сбора: ${runs.length}`,
].join('\n');
return [{ json: { text, archive_count: archiveCount } }];
"""


def daily_report():
    f = Flow("Lead Engine · 6 Daily report")
    f.add("Every day at 20:00", "n8n-nodes-base.scheduleTrigger", 1.2,
          {"rule": {"interval": [{"field": "days", "daysInterval": 1, "triggerAtHour": 20}]}}, y=200)
    f.x -= 260
    f.add("Run from dashboard", "n8n-nodes-base.webhook", 2,
          {"httpMethod": "POST", "path": "lead-engine/report", "responseMode": "onReceived", "options": {}},
          y=420, webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, "lead-engine/report")))
    f.add("Load profile (Python API)", "n8n-nodes-base.httpRequest", HTTP_V,
          http("GET", f"{API}/profiles/{PROFILE}"), after=["Every day at 20:00", "Run from dashboard"], **RETRY)
    f.add("Read today runs", "n8n-nodes-base.airtable", AIRTABLE_V,
          airtable_search("Runs", ["Run", "New posts", "Job posts", "Agencies", "Without contact",
                                   "Archived", "Leads created", "Leads updated", "Errors"], TODAY_KYIV % "Started at"),
          creds=AIRTABLE, after="Load profile (Python API)", alwaysOutputData=True, **RETRY)
    f.add("Read today leads", "n8n-nodes-base.airtable", AIRTABLE_V,
          airtable_search("Leads", ["Dedupe key", "Tier", "Sent from archive"], TODAY_KYIV % "First seen"),
          creds=AIRTABLE, after="Read today runs", alwaysOutputData=True, executeOnce=True, **RETRY)
    f.add("Build honest report", "n8n-nodes-base.code", CODE_V, code(REPORT_JS), after="Read today leads")
    f.add("Telegram: send report", "n8n-nodes-base.telegram", TG_V, {
        "chatId": ALERT_CHAT, "text": "={{ $json.text }}",
        "additionalFields": {"appendAttribution": False},
    }, creds=TELEGRAM, after="Build honest report", **RETRY)
    f.x -= 260
    f.add("Archive top-up needed?", "n8n-nodes-base.code", CODE_V,
          code("return $json.archive_count > 0 ? [{ json: { count: $json.archive_count } }] : [];"),
          y=500, after="Build honest report")
    f.add("Hand archive leads to juniors", "n8n-nodes-base.httpRequest", HTTP_V,
          http("POST", "http://localhost:5678/webhook/lead-engine/archive",
               body="={{ JSON.stringify({ count: $json.count, reason: 'daily target missed' }) }}"),
          y=500, after="Archive top-up needed?", onError="continueRegularOutput")
    return f



# ------------------------------------------------------ 7. archive -> juniors

ARCHIVE_PICK_JS = r"""
// Best archive leads that have a contact and were never handed out.
// They are real companies, just with a low score: good practice for juniors.
const req = $('Run from dashboard or report').first().json;
const count = Math.max(1, Math.min(50, parseInt(req.body?.count ?? req.query?.count) || 10));
const pool = $input.all().map(i => ({ id: i.json.id, f: i.json.fields ?? i.json })).filter(x => x.f['Dedupe key']);
pool.sort((a, b) => (b.f['Score'] || 0) - (a.f['Score'] || 0));
const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
return pool.slice(0, count).map(({ id, f }) => {
  const urls = String(f['Post URLs'] || '').split('\n').filter(Boolean);
  const contacts = [f['Phone'] && `📞 ${esc(f['Phone'])}`, f['Telegram'] && `✈️ ${esc(f['Telegram'])}`,
                    f['Email'] && `✉️ ${esc(f['Email'])}`].filter(Boolean).join('  ');
  const text = [
    `📦 <b>Из архива · ${f['Score'] ?? 0}/100 · Junior${f['Language'] === 'en' ? ' · EN' : ''}</b>`,
    `<b>${esc(f['Company'])}</b> — ${esc(f['Matched role'] || 'роль не определена')}`,
    `📍 ${esc(f['Location'] || 'локация не указана')}`,
    contacts,
    `\n📊 ${esc(f['Score breakdown'] || '')}`,
    urls.length ? `🔗 ${urls.slice(0, 8).map((u, i) => `<a href="${esc(u)}">${i + 1}</a>`).join(' · ')}` : '',
  ].filter(Boolean).join('\n');
  return { json: { record_id: id, chat_id: 'JUNIOR_CHAT', text } };
});
"""

ARCHIVE_MARK_JS = r"""
// Move handed-out leads to Junior and remember when, so they are never sent twice.
const now = new Date().toISOString();
const ids = $('Pick best archive leads').all().map(i => i.json.record_id);
const out = [];
for (let i = 0; i < ids.length; i += 10)
  out.push({ json: { body: { typecast: true, records: ids.slice(i, i + 10).map(id =>
    ({ id, fields: { 'Tier': 'junior', 'Sent from archive': now } })) } } });
return out;
"""

ARCHIVE_FORMULA = ("AND({Tier}='archive', {Status}='New', {Sent from archive}=BLANK(), "
                   "OR({Phone}!='', {Telegram}!='', {Email}!=''), NOT(FIND('Excluded', {Reasons})))")


def archive_to_juniors():
    f = Flow("Lead Engine · 7 Archive to juniors")
    f.add("Run from dashboard or report", "n8n-nodes-base.webhook", 2,
          {"httpMethod": "POST", "path": "lead-engine/archive", "responseMode": "onReceived", "options": {}},
          webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, "lead-engine/archive")))
    f.add("Read archive with contacts", "n8n-nodes-base.airtable", AIRTABLE_V,
          airtable_search("Leads", ["Dedupe key", "Company", "Score", "Matched role", "Location", "Phone",
                                    "Telegram", "Email", "Score breakdown", "Post URLs", "Language"], ARCHIVE_FORMULA),
          creds=AIRTABLE, after="Run from dashboard or report", **RETRY)
    f.add("Pick best archive leads", "n8n-nodes-base.code", CODE_V,
          code(ARCHIVE_PICK_JS.replace("'JUNIOR_CHAT'", f"'{JUNIOR_CHAT}'")), after="Read archive with contacts")
    f.add("Telegram: send to juniors", "n8n-nodes-base.telegram", TG_V, {
        "chatId": "={{ $json.chat_id }}",
        "text": "={{ $json.text }}",
        "replyMarkup": "inlineKeyboard",
        "inlineKeyboard": {"rows": [{"row": {"buttons": [
            {"text": "✅ Беру", "additionalFields": {"callback_data": "=take:{{ $json.record_id }}"}},
            {"text": "❌ Не подходит", "additionalFields": {"callback_data": "=skip:{{ $json.record_id }}"}},
        ]}}]},
        "additionalFields": {"appendAttribution": False, "parse_mode": "HTML", "disable_web_page_preview": True},
    }, creds=TELEGRAM, after="Pick best archive leads", **RETRY)
    f.add("Mark as handed out", "n8n-nodes-base.code", CODE_V, code(ARCHIVE_MARK_JS), after="Telegram: send to juniors")
    f.add("Airtable: move to Junior", "n8n-nodes-base.httpRequest", HTTP_V,
          http("PATCH", f"https://api.airtable.com/v0/{BASE}/Leads", body="={{ JSON.stringify($json.body) }}",
               auth="airtable", batch_ms=250),
          creds=AIRTABLE, after="Mark as handed out", **RETRY)
    return f


# ----------------------------------------------------------------- deploy

PRIVATE_IDS = ["TELEGRAM_ALERT_CHAT_ID", "TELEGRAM_SENIOR_CHAT_ID", "TELEGRAM_JUNIOR_CHAT_ID",
               "ADZUNA_APP_ID", "AIRTABLE_BASE_ID"]


def deploy(flow, settings, existing):
    body = {"name": flow.name, "nodes": flow.nodes, "connections": flow.connections, "settings": settings}
    if flow.name in existing:
        wid = existing[flow.name]["id"]
        n8n("PUT", f"/workflows/{wid}", body)
        print(f"update {flow.name} ({wid})")
    else:
        wid = n8n("POST", "/workflows", body)["id"]
        print(f"create {flow.name} ({wid})")
    out = ROOT / "n8n" / "workflows" / (flow.name.split("· ")[1].lower().replace(" ", "_") + ".json")
    # The exported copy goes to GitHub: personal ids are replaced with placeholders.
    text = json.dumps({**body, "id": wid}, indent=2, ensure_ascii=False)
    for key in PRIVATE_IDS:
        if os.getenv(key):
            text = text.replace(os.environ[key], f"<{key}>")
    out.write_text(text)
    return wid


def main():
    existing = {w["name"]: w for w in list_all("/workflows")}
    base = {"executionOrder": "v1", "timezone": "Europe/Kyiv"}
    err_id = deploy(error_alerts(), base, existing)
    with_alerts = {**base, "errorWorkflow": err_id}
    proc_id = deploy(process_leads(), with_alerts, existing)
    deploy(collect_telegram(proc_id), with_alerts, existing)
    deploy(collect_adzuna(proc_id), with_alerts, existing)
    deploy(sales_buttons(), {**with_alerts, "saveDataSuccessExecution": "none"}, existing)
    deploy(daily_report(), with_alerts, existing)
    deploy(archive_to_juniors(), with_alerts, existing)


if __name__ == "__main__":
    main()
