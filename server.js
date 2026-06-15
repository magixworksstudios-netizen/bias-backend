// ================================================================
// B.I.A.S BACKEND SERVER v2 — server.js
// Node.js + Express + Supabase caching + Firebase Auth
//
// HOW IT WORKS:
// 1. App sends request → server checks Supabase for cached data
// 2. If found in Supabase → return instantly (free, no Claude call)
// 3. If not found → call Claude API → save to Supabase → return
// 4. Next user asking same pair/date → Supabase has it → instant
//
// Over time Supabase fills up with every date ever requested.
// Eventually historical mode works entirely from Supabase.
//
// DEPLOY TO: Railway.app (free tier)
// ================================================================

const express    = require("express");
const cors       = require("cors");
const app        = express();
app.use(cors({ origin: "*" }));
app.use(express.json());

// ── ENVIRONMENT VARIABLES ──────────────────────────────────────
// Add these in Railway.app → Variables tab
const ANTHROPIC_KEY      = process.env.ANTHROPIC_API_KEY   || "";
const SUPABASE_URL        = process.env.SUPABASE_URL         || "";
const SUPABASE_SERVICE_KEY= process.env.SUPABASE_SERVICE_KEY || ""; // service_role key (not anon)
const FIREBASE_PROJECT_ID = process.env.FIREBASE_PROJECT_ID  || "";
const PORT               = process.env.PORT               || 3001;

// ── SUPABASE CLIENT ────────────────────────────────────────────
const { createClient } = require("@supabase/supabase-js");
const supabase = createClient(SUPABASE_URL, SUPABASE_SERVICE_KEY);

// ── FIREBASE ADMIN (for verifying user tokens) ─────────────────
let firebaseAdmin = null;
try {
  const admin = require("firebase-admin");
  if (!admin.apps.length) {
    admin.initializeApp({
      credential: admin.credential.applicationDefault(),
      projectId: FIREBASE_PROJECT_ID,
    });
  }
  firebaseAdmin = admin;
  console.log("Firebase Admin initialised");
} catch (e) {
  console.log("Firebase Admin not configured — auth verification skipped");
}

// ── JSON EXTRACTOR ──────────────────────────────────────────────
function extractJSON(raw) {
  const text = raw.replace(/```json\n?/gi,"").replace(/```\n?/g,"").trim();
  let start = -1;
  for (let i=0;i<text.length;i++){if(text[i]==="{"){start=i;break;}}
  if(start<0)throw new Error("No JSON in response");
  let depth=0,inStr=false,esc=false;
  for(let i=start;i<text.length;i++){
    const c=text[i];
    if(esc){esc=false;continue;}
    if(c==="\\"&&inStr){esc=true;continue;}
    if(c==='"'){inStr=!inStr;continue;}
    if(inStr)continue;
    if(c==="{")depth++;
    if(c==="}"){depth--;if(depth===0)return JSON.parse(text.slice(start,i+1));}
  }
  throw new Error("Unbalanced JSON");
}

// ── CALL CLAUDE API ─────────────────────────────────────────────
async function callClaude(prompt) {
  const res = await fetch("https://api.anthropic.com/v1/messages",{
    method:"POST",
    headers:{
      "Content-Type":"application/json",
      "x-api-key": ANTHROPIC_KEY,
      "anthropic-version":"2023-06-01",
    },
    body: JSON.stringify({
      model:"claude-sonnet-4-20250514",
      max_tokens:1200,
      messages:[{role:"user",content:prompt}],
    }),
  });
  const d = await res.json();
  if(d.error)throw new Error(d.error.message||"Claude API error");
  const text=(d.content||[]).filter(c=>c.type==="text").map(c=>c.text).join("");
  if(text.includes("exceeded_limit"))throw new Error("Rate limit — wait 60 seconds");
  return extractJSON(text);
}

// ── SUPABASE CACHE: CHECK ───────────────────────────────────────
async function getFromSupabase(symbol, snapshotDate, isReplay) {
  try {
    const { data, error } = await supabase
      .from("bias_snapshots")
      .select("*")
      .eq("symbol", symbol)
      .eq("snapshot_date", snapshotDate)
      .eq("is_replay", isReplay)
      .order("created_at", { ascending:false })
      .limit(1)
      .single();
    if(error || !data) return null;
    return data;
  } catch(e) {
    return null;
  }
}

// ── SUPABASE CACHE: SAVE ────────────────────────────────────────
async function saveToSupabase(symbol, snapshotDate, isReplay, analysis) {
  try {
    const row = {
      symbol,
      snapshot_date: snapshotDate,
      is_replay: isReplay,
      bias:         analysis.bias,
      confidence:   analysis.confidence,
      weekly_pips:  analysis.weeklyPips,
      monthly_pips: analysis.monthlyPips,
      yearly_pips:  analysis.yearlyPips,
      atr_base:     analysis.atrBase,
      atr_adjusted: analysis.atrAdjusted,
      sl_pips:      analysis.slPips,
      wick_min:     analysis.wickMin,
      wick_max:     analysis.wickMax,
      structure_change_zone: analysis.structureChangeZone,
      targets:      analysis.targets,
      trade_framing:analysis.tradeFraming,
      summary:      analysis.summary,
      drivers:      analysis.drivers,
      learn_note:   analysis.learnNote,
      adaptive_note:analysis.adaptiveNote,
      source:       "ai",
    };
    const { error } = await supabase
      .from("bias_snapshots")
      .upsert(row, { onConflict:"symbol,snapshot_date,is_replay" });
    if(error) console.error("Supabase save error:", error.message);
    else console.log(`[CACHED] ${symbol} ${snapshotDate} replay=${isReplay}`);
  } catch(e) {
    console.error("Supabase save failed:", e.message);
  }
}

// ── PROMPTS ─────────────────────────────────────────────────────
function buildPairPrompt(symbol, replayDate) {
  const ctx = replayDate
    ? `DATE REPLAY: Analyse ${symbol} AS OF ${replayDate}. Use training knowledge of what conditions existed on that date. This is for chart backtesting.`
    : `Analyse ${symbol} using your most recent knowledge of current macro conditions.`;
  return `MacroEdge institutional analyst. ${ctx}
Modern volatility 2024-2026 is 1.5-2.5x pre-2020. Gold ATR=300-800 pips/day.
Return ONLY this JSON:
{"bias":"SELL","confidence":84,"weeklyPips":-170,"monthlyPips":-470,"yearlyPips":-1800,"atrBase":65,"atrAdjusted":142,"slPips":182,"slNote":"182p SL","wickMin":18,"wickMax":42,"wickPct":"18-28% of ATR","structureChangeZone":128,"targets":{"15M":11,"1H":27,"4H":84,"1D":152,"1W":170,"1M":470,"1Y":1800},"tradeFraming":{"intraday":"Target 27p wick 18p stop 45p","daily":"Target 84p wick 28p stop 110p","weekly":"Target 170p wick 42p stop 182p","monthly":"Target 470p wick 120p stop 560p"},"summary":"4-5 sentences: WHY — central bank policies, data, surprise magnitude, priced-in analysis, psychology","drivers":["driver 1","driver 2","driver 3","driver 4"],"learnNote":"Educational insight","adaptiveNote":"Priced-in analysis","isLive":true}`;
}

function buildMacroPrompt() {
  return `MacroEdge. Using your training knowledge of current 2025-2026 macro conditions, provide a market overview.
Return ONLY JSON:
{"macroTheme":"one sentence","dxy":103.45,"keyEvents":"key events","riskSentiment":"Risk-Off","topSetups":[{"rank":1,"pair":"USD/JPY","bias":"BUY","confidence":91,"weeklyPips":215,"note":"brief"},{"rank":2,"pair":"GBP/JPY","bias":"BUY","confidence":86,"weeklyPips":275,"note":"brief"},{"rank":3,"pair":"EUR/USD","bias":"SELL","confidence":84,"weeklyPips":170,"note":"brief"},{"rank":4,"pair":"NZD/USD","bias":"SELL","confidence":79,"weeklyPips":108,"note":"brief"},{"rank":5,"pair":"XAU/USD","bias":"BUY","confidence":71,"weeklyPips":820,"note":"brief"}],"isLive":true}`;
}

function buildCOTPrompt(currency, replayDate) {
  const ctx = replayDate
    ? `AS OF ${replayDate} — use historical knowledge of COT positioning at that date.`
    : `Using your most recent knowledge of CFTC COT data.`;
  return `MacroEdge COT analyst. ${ctx}
Return ONLY JSON:
{"currency":"${currency}","bias":"Bullish","biasStrength":"Strong","instLongPct":58,"instShortPct":42,"retailLongPct":32,"retailShortPct":68,"commercialLongPct":44,"commercialShortPct":56,"netInstContracts":45230,"weeklyChange":"+4200","trend":"Increasing longs","signal":"Plain English summary of what this positioning means","summary":"3-4 sentences","shortTermOutlook":"Next 1-2 weeks","longTermOutlook":"Next 1-3 months","keyTakeaway":"Most actionable insight","contrarian":"Contrarian signal analysis","pairImpacts":[{"pair":"USD/JPY","direction":"BUY","reason":"brief"}],"weeklyHistory":[{"week":"W-7","instLong":52,"retLong":48},{"week":"W-6","instLong":53,"retLong":46},{"week":"W-5","instLong":55,"retLong":44},{"week":"W-4","instLong":55,"retLong":42},{"week":"W-3","instLong":56,"retLong":40},{"week":"W-2","instLong":57,"retLong":35},{"week":"W-1","instLong":57,"retLong":33},{"week":"Current","instLong":58,"retLong":32}],"isLive":true}`;
}

// ── OPTIONAL FIREBASE TOKEN VERIFICATION ───────────────────────
async function verifyToken(req) {
  if (!firebaseAdmin) return true; // Skip if Firebase not configured
  const auth = req.headers.authorization;
  if (!auth || !auth.startsWith("Bearer ")) return false;
  try {
    await firebaseAdmin.auth().verifyIdToken(auth.replace("Bearer ",""));
    return true;
  } catch(e) {
    return false;
  }
}

// ── TODAY'S DATE ────────────────────────────────────────────────
function todayStr() {
  return new Date().toISOString().split("T")[0];
}

// ================================================================
// ROUTES
// ================================================================

// Health check
app.get("/", (req, res) => {
  res.json({
    status: "B.I.A.S Backend Running",
    supabase: SUPABASE_URL ? "connected" : "not configured",
    firebase: firebaseAdmin ? "connected" : "not configured",
    claude: ANTHROPIC_KEY ? "configured" : "missing key",
    timestamp: new Date().toISOString(),
  });
});

// ── MAIN ANALYSIS ENDPOINT ──────────────────────────────────────
// POST /api/analyze
// Body: { symbol: "EUR/USD", replayDate: "Mar 15 2022" | null }
app.post("/api/analyze", async (req, res) => {
  const { symbol, replayDate } = req.body;
  if (!symbol) return res.status(400).json({ success:false, error:"symbol required" });

  const isReplay   = !!replayDate;
  const dateKey    = replayDate || todayStr();

  try {
    // 1. Check Supabase cache first
    const cached = await getFromSupabase(symbol, dateKey, isReplay);
    if (cached) {
      console.log(`[SUPABASE HIT] ${symbol} ${dateKey}`);
      const data = {
        bias:          cached.bias,
        confidence:    cached.confidence,
        weeklyPips:    cached.weekly_pips,
        monthlyPips:   cached.monthly_pips,
        yearlyPips:    cached.yearly_pips,
        atrBase:       cached.atr_base,
        atrAdjusted:   cached.atr_adjusted,
        slPips:        cached.sl_pips,
        wickMin:       cached.wick_min,
        wickMax:       cached.wick_max,
        structureChangeZone: cached.structure_change_zone,
        targets:       cached.targets,
        tradeFraming:  cached.trade_framing,
        summary:       cached.summary,
        drivers:       cached.drivers,
        learnNote:     cached.learn_note,
        adaptiveNote:  cached.adaptive_note,
        isLive:        true,
        fromCache:     true,
        cachedAt:      cached.created_at,
      };
      return res.json({ success:true, data, fromCache:true });
    }

    // 2. Not in cache — call Claude
    console.log(`[CLAUDE CALL] ${symbol} ${dateKey}`);
    const prompt = buildPairPrompt(symbol, replayDate);
    const result = await callClaude(prompt);
    result.isLive = true;

    // 3. Save to Supabase for future users
    await saveToSupabase(symbol, dateKey, isReplay, result);

    res.json({ success:true, data:result, fromCache:false });

  } catch(err) {
    console.error(`[ERROR] ${symbol}:`, err.message);
    res.status(500).json({ success:false, error: err.message });
  }
});

// ── MACRO OVERVIEW ENDPOINT ─────────────────────────────────────
// POST /api/macro
app.post("/api/macro", async (req, res) => {
  const dateKey = todayStr();
  try {
    const cached = await getFromSupabase("MACRO", dateKey, false);
    if (cached && cached.summary) {
      return res.json({ success:true, data: JSON.parse(cached.summary), fromCache:true });
    }
    const result = await callClaude(buildMacroPrompt());
    // Save macro as JSON string in summary field
    await supabase.from("bias_snapshots").upsert({
      symbol:"MACRO", snapshot_date:dateKey, is_replay:false,
      summary: JSON.stringify(result), source:"ai",
    }, { onConflict:"symbol,snapshot_date,is_replay" });
    res.json({ success:true, data:result, fromCache:false });
  } catch(err) {
    res.status(500).json({ success:false, error:err.message });
  }
});

// ── COT DATA ENDPOINT ───────────────────────────────────────────
// POST /api/cot  { currency: "USD", replayDate: null }
app.post("/api/cot", async (req, res) => {
  const { currency, replayDate } = req.body;
  if (!currency) return res.status(400).json({ success:false, error:"currency required" });

  const dateKey  = replayDate || todayStr();
  const cacheKey = `COT_${currency}`;

  try {
    // Check Supabase COT table first (real CFTC data from fetch_cot_data.py)
    const { data: cotRow } = await supabase
      .from("cot_positioning")
      .select("*")
      .eq("currency", currency)
      .lte("report_date", dateKey)
      .order("report_date", { ascending:false })
      .limit(1)
      .single();

    if (cotRow) {
      // Have real CFTC data — enrich with AI analysis
      const cachedAnalysis = await getFromSupabase(cacheKey, dateKey, !!replayDate);
      if (cachedAnalysis) {
        return res.json({ success:true, data: JSON.parse(cachedAnalysis.summary||"{}"), fromCache:true });
      }
      // Call Claude for the analysis text but use real positioning numbers
      const prompt = buildCOTPrompt(currency, replayDate);
      const aiResult = await callClaude(prompt);
      // Override with real CFTC numbers
      aiResult.instLongPct    = cotRow.inst_long_pct;
      aiResult.instShortPct   = cotRow.inst_short_pct;
      aiResult.retailLongPct  = cotRow.retail_long_pct;
      aiResult.retailShortPct = cotRow.retail_short_pct;
      aiResult.netInstContracts = cotRow.net_inst_contracts;
      aiResult.weeklyChange   = cotRow.weekly_change;
      aiResult.reportDate     = cotRow.report_date;
      aiResult.isLive         = true;
      aiResult.realData       = true;
      // Cache the analysis
      await supabase.from("bias_snapshots").upsert({
        symbol: cacheKey, snapshot_date: dateKey, is_replay: !!replayDate,
        summary: JSON.stringify(aiResult), source:"ai",
      }, { onConflict:"symbol,snapshot_date,is_replay" });
      return res.json({ success:true, data:aiResult, fromCache:false, realCOTData:true });
    }

    // No real CFTC data — pure AI analysis
    const result = await callClaude(buildCOTPrompt(currency, replayDate));
    res.json({ success:true, data:result, fromCache:false });

  } catch(err) {
    res.status(500).json({ success:false, error:err.message });
  }
});

// ── REPLAY PRELOAD ENDPOINT ─────────────────────────────────────
// POST /api/replay/preload  { date: "Mar 15 2022" }
// Pre-fetches top 5 pairs for a replay date and caches them all
app.post("/api/replay/preload", async (req, res) => {
  const { date } = req.body;
  if (!date) return res.status(400).json({ success:false, error:"date required" });

  const TOP_PAIRS = ["EUR/USD","GBP/USD","USD/JPY","XAU/USD","GBP/JPY"];
  const results   = {};
  const errors    = [];

  for (const symbol of TOP_PAIRS) {
    try {
      // Check cache first
      const cached = await getFromSupabase(symbol, date, true);
      if (cached) {
        results[symbol] = { fromCache:true };
        console.log(`[PRELOAD CACHE HIT] ${symbol} ${date}`);
        continue;
      }
      // Fetch from Claude
      const result = await callClaude(buildPairPrompt(symbol, date));
      result.isLive = true;
      await saveToSupabase(symbol, date, true, result);
      results[symbol] = { fromCache:false };
      console.log(`[PRELOAD FETCHED] ${symbol} ${date}`);
      // Small delay to avoid rate limits
      await new Promise(r => setTimeout(r, 800));
    } catch(e) {
      errors.push({ symbol, error: e.message });
      console.error(`[PRELOAD ERROR] ${symbol}:`, e.message);
    }
  }

  res.json({ success:true, date, results, errors });
});

// ── CACHE STATS ─────────────────────────────────────────────────
app.get("/api/cache-stats", async (req, res) => {
  try {
    const { count: total }   = await supabase.from("bias_snapshots").select("*", { count:"exact", head:true });
    const { count: live }    = await supabase.from("bias_snapshots").select("*", { count:"exact", head:true }).eq("is_replay",false);
    const { count: replay }  = await supabase.from("bias_snapshots").select("*", { count:"exact", head:true }).eq("is_replay",true);
    const { count: cotRows } = await supabase.from("cot_positioning").select("*", { count:"exact", head:true });
    const { count: econRows} = await supabase.from("economic_releases").select("*", { count:"exact", head:true });
    res.json({ total, live, replay, cotRows, econRows });
  } catch(e) {
    res.status(500).json({ error:e.message });
  }
});

// ── START ────────────────────────────────────────────────────────
app.listen(PORT, () => {
  console.log(`\nB.I.A.S Backend on :${PORT}`);
  console.log(`Supabase: ${SUPABASE_URL ? "connected" : "NOT SET"}`);
  console.log(`Claude:   ${ANTHROPIC_KEY ? "configured" : "NOT SET"}`);
  console.log(`Firebase: ${firebaseAdmin ? "ready" : "optional — skipped"}\n`);
});
