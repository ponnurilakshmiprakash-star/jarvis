# J.A.R.V.I.S. — your laptop's always-on AI assistant

A voice-first assistant with a golden holographic HUD that actually operates this Windows laptop. It starts with
Windows, waits quietly in the tray, wakes when you say **"Hey Jarvis"**, does what you ask, runs your routines on
schedule and warns you about battery, overheating, memory, disk and internet problems. Everything it uses is free,
and it keeps working (more simply) when the internet is down.

## Start
1. Double-click **setup.bat** once (installs everything and downloads the offline wake-word model).
2. Double-click **start_jarvis.bat**. From then on JARVIS starts by itself when you log in to Windows
   (untick **Start with Windows** to stop that). If Windows skips it at login (it did on one PC), add a
   scheduled task named `JARVIS (start at sign-in)` that runs
   `.venv\Scripts\pythonw.exe "D:\jarvis\jarvis.py" --background` at log on; the same setting turns it on and off,
   and a second start does nothing while JARVIS already runs.
3. Optional but recommended: add free backup keys to `.env` (see below), then restart JARVIS from the tray.

## Talk to it
| How | What happens |
|---|---|
| Say **"Hey Jarvis, …"** (or just **"Jarvis, …"**) | Works anytime, even with the window closed. The wake word is detected *offline*; when it is only half sure it heard its name, it double-checks that one phrase with the offline Whisper model on this laptop (only a fairly confident score that Whisper rejects gets a second opinion online; `JARVIS_WAKE_CHECK=cloud` checks online first). Nothing else leaves the laptop until you say it. |
| **Ctrl+Alt+J** anywhere | Talk now (also interrupts JARVIS if it's speaking). |
| Click the orb or 🎤 | Same as Ctrl+Alt+J. |
| Type in the box | Same as speaking. |
| Keep talking | After it answers a spoken command, JARVIS chimes and listens ~8 s for your next one: no "Hey Jarvis" needed. Say **"that's all"** / **"thanks"** (or just stay quiet) to end the conversation. In this mode it ignores filler ("so yeah", "you know"), other people's voices and talk that isn't meant for it; they can still say "Hey Jarvis". |
| Talk over it | Just start talking while JARVIS is speaking (reading messages, answering...): it goes quiet and listens to what you say. It compares what the mic hears with what it is playing, so a normal voice is enough; it also leaves a short breath between sentences to listen in. If what it "heard" turns out to be its own words coming back from the speakers, it ignores them and finishes its sentence. Other people talking, the TV and filler don't count: if Voice ID says the voice isn't yours, JARVIS carries on unless they say "Jarvis" or "stop". "Hey Jarvis" works while it talks too. |
| Everyday commands | **"Open Notepad"**, **"open YouTube"**, **"close Chrome"**, **"volume 30"**, **"volume up"**, **"mute"**, **"pause the music"**, **"next song"**, **"what time is it"** are done at once, without asking the AI (well under a second instead of 2-4 s), and without dropping what JARVIS is doing. Only the whole, plain command counts: "open Notepad and type hello", "close it" or "open my homework" go to the AI as before, as does an app it can't open. Apps are the common ones plus anything in your Start menu by its exact name. Not for other people's voices or conversation mode. `JARVIS_SHORTCUTS=off` turns them off. |
| Ask something new | A new spoken or typed request **drops** whatever JARVIS was in the middle of and does the new one (scheduled routines and requests from your phone still run afterwards). |
| Say **"stop"** / press **Esc** / ■ | Stops speaking and cancels the current task. |

When the window is hidden, a small golden orb floats above the taskbar while JARVIS listens, thinks and answers.
Click it to open the full window. Closing the window only hides it to the tray (right-click the tray icon to quit).

## Holo desk: the full-screen command centre
Say **"open the holo desk"** (or "Jarvis, holo desk", "show me the command centre"), press **Ctrl+Alt+H**, click
**Holo desk** in the window or the tray menu, or run `pythonw jarvis.py --desk`. "Close the holo desk" or Ctrl+Alt+H
again closes it. Everything in the normal window keeps working exactly as before; the desk is an extra, bigger view.

| Panel | What it shows, live |
|---|---|
| Orb (centre) | A 3D holographic orb that listens (ripples with your voice), thinks (scanner sweep), works and speaks (waveform ring) with JARVIS. Click it to talk. Under it: what was last said, quick actions (brief me, messages, focus 25 / end focus, deadlines, screen time, spending, new chat) and a command bar with media and volume controls |
| System | CPU, memory and NVIDIA GPU gauges (GPU load, temperature and memory, only on mains power so a laptop GPU isn't woken on battery), every CPU core, CPU and network history, battery, disk space and disk activity, uptime |
| Processes | The busiest apps, with all of an app's processes added together (Chrome ×14) |
| Today | Weather (once JARVIS knows your city), the next two days of your calendar with countdowns, deadlines with "today / tomorrow / overdue" badges |
| Operations | What JARVIS is busy with: focus timer, recording, answering mode and calls, interpreter, gestures, background research (click a finished one to hear it), "tell me when…" watchers, your next routines, lead follow-ups due (click one for a draft), and which guards are on (intruder alert, eye breaks, posture) |
| Comms | The conversation, as in the window |
| Activity | Who messaged or called, reminders and alerts, with a pop-up for new ones (who, never what) |
| Vitals | Screen time today against yesterday, top apps and the hours you used the laptop; spending this month against your budget, by category |
| Markets | Nifty, Sensex, Bank Nifty and your watchlist with the day's move (refreshed every minute while the market is open), price alerts set, and your paper trading account; click a row to ask about it |

Keys on the desk: **/** to type, **Ctrl+Space** to talk, **Esc** to stop, **F** for full screen. The wake word and
"speak replies" switches are in the top bar. The desk opens in Edge (or Chrome/Brave) as its own window with its
own private profile, so it never lands in your browser's history or sync. It uses about half a CPU core while it's in
front (less behind other windows) and nothing once closed.

## Markets and trading
- **Market watch** (no account needed; prices from Yahoo Finance, NSE/BSE first): "what's Reliance at?", "TCS,
  Infosys and Wipro", "how are the markets?" (Nifty, Sensex, Bank Nifty and your watchlist), "how has TCS done this
  year?", "news about HDFC Bank", "show me the Infosys chart". Also US shares, gold, crude, bitcoin and currencies.
- **Watchlist and price alerts**: "add Reliance to my watchlist", "tell me when HDFC Bank goes above 1800", "tell me
  if Infosys falls 3%". Add "and call me" to have your phone rung as well. Alerts are checked every minute while the
  market is open and fire once.
- **Your holdings** (a record you type in, any broker): "I own 10 TCS at 3400", "how's my portfolio?" (P&L in rupees,
  foreign shares converted).
- **Paper trading** with pretend money (1,00,000 to start, `JARVIS_PAPER_CASH`) at real prices: "paper trade: buy 5
  Reliance", "paper buy Infosys for 20,000", "how's my paper portfolio?", "reset paper trading".
- **Real orders through Upstox** (its trading API is free). Once: create an app at
  account.upstox.com/developer/apps with the redirect URL `http://127.0.0.1:47665/upstox`, put its key and secret in
  `.env` (`UPSTOX_API_KEY`, `UPSTOX_API_SECRET`) and restart. Then "connect Upstox" opens Upstox's own sign-in page:
  you sign in there (JARVIS never sees your password or PIN); Upstox sign-ins last about a day. After that: "my
  Upstox holdings / positions / funds / orders", "buy 5 Reliance on Upstox", "sell 10 Infosys at a limit of 1200",
  "cancel my last order". **Every order and cancel is read back and needs your yes** (voice, click or Telegram),
  whatever `JARVIS_CONFIRM` says; orders above `JARVIS_TRADE_MAX_VALUE` (default 10,000) are refused; routines,
  background jobs and other voices can't trade; every attempt is written to `data/orders.log`. When the market is
  closed, say "as an after-market order". `UPSTOX_SANDBOX_TOKEN` sends orders to Upstox's sandbox to try it safely.
- JARVIS gives facts and numbers, not tips: it won't tell you what to buy or sell, and it isn't a financial adviser.
  Trading can lose money.

## Sales and marketing
- **Brand profile** so everything sounds like you: "our business is Sri Sai Tiffins, home-style food for students in
  Guntur, friendly tone, WhatsApp 98...".
- **Content writer**: Instagram/Facebook posts and captions, ad copy (several angles), product descriptions (website,
  Amazon/Flipkart/Meesho, WhatsApp catalogue), email campaigns, WhatsApp broadcasts, blog articles, short-video scripts
  (Reels/Shorts), slogans, hashtags, a content calendar and sales pitches, in English, Telugu or Hindi. Each is saved
  in Documents\JARVIS Marketing. "Write 3 ad versions for the Diwali offer", "make a 7-day content plan".
- **Leads and follow-ups** (a small CRM): "add a lead: Ravi from Green Mart, wants 50 boxes, follow up Friday", "Ravi
  is interested", "who do I need to follow up with?", "draft a follow-up to Ravi", "how's my pipeline?". JARVIS
  nudges you (and your Telegram) when follow-ups are due, and the holo desk lists them. Nothing is ever sent to a lead
  unless you say "send it".
- **Market research** in the background: "research the market for handmade candles in Chennai" (customers,
  competitors and their prices, demand, gaps, next steps, with sources).

## Websites
"Build a website for my tiffin service: menu, prices, timings and a WhatsApp order button" writes a complete,
mobile-friendly one-page site and opens it in your browser. "Make the header green", "add a gallery section", "add my
photo C:\...\shop.jpg", "undo that change", "list my websites". Sites live in Documents\JARVIS Sites (every
earlier version is kept). **"Publish the tiffin website"** (and a yes) puts it online for free on GitHub Pages, in the
same repository as JARVIS's privacy page (the `site` folder), at
`https://<you>.github.io/<repo>/sites/<name>/`; "take the tiffin website down" removes it. Nothing is published
unless you say so.

## JARVIS calls your phone
"Call me in 20 minutes to remind me to leave", "call me now", "tell me when Reliance crosses 1500 and call me". Your
phone rings and a voice reads the message. Two ways:

- **Twilio** (a real phone call to your number): sign up at twilio.com (free trial credit, then paid per minute
  plus a monthly number), get a Twilio number, verify your own number (a trial account can only call verified
  numbers) and allow calls to your country (Voice > Settings > Geo permissions). Put `TWILIO_ACCOUNT_SID`,
  `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` and `JARVIS_CALL_PHONE` (yours, with country code) in `.env`. Trial
  calls start with a short Twilio notice; press any key to hear JARVIS. If you don't answer, JARVIS tells you on
  Telegram what the call was about.
- **CallMeBot** (free Telegram voice calls): in Telegram open **@CallMeBot_txtbot** and send `/start` once. JARVIS
  rings the Telegram account in `JARVIS_CALL_ME` (your @username or phone number with country code), or your
  paired Telegram account if it has a @username. Its free line is often busy ("FLOOD"), so JARVIS retries for
  about five minutes and then tells you.
- **ntfy** (free, works anywhere with internet): not a call, but an urgent alert that buzzes hard and pops up on
  your phone. Install the free **ntfy** app, tap **+** and subscribe to a private topic name (hard to guess, like
  `jarvis-` and random letters: anyone who knows the name can read the alerts), then put the same name in `.env`
  as `JARVIS_NTFY_TOPIC`. JARVIS sends it when a call can't get through (CallMeBot busy or failing). For the
  loudest alert, turn on "Keep alerting for highest priority" in ntfy's settings (if your version has it) and let
  ntfy's urgent notifications override Do Not Disturb.

JARVIS tries Twilio first when it's set up, then CallMeBot, then ntfy (`JARVIS_CALL_PROVIDER=twilio`, `callmebot`
or `ntfy` to use only one). For a fixed time or every day, make it a routine: "every weekday at 6:30 call me to
wake up".

## YouTube studio: original faceless videos
"Give me video ideas for my channel", "write a Short script about how noise-cancelling headphones work", "make a
Short about it", "make a long video about AI chips in phones", "how's the video coming?", "play the new video",
**"upload it"**. JARVIS researches the topic, writes its own script, narrates it with a neural voice, adds stock
footage, burned-in captions, a hook banner, an outro card and a thumbnail, and saves it all for you to review in
Documents\JARVIS Studio\<title>\: video.mp4, thumbnail.png, script.md, sources.md, credits.md and description.txt
(sources and credits, ready to paste into YouTube). A Short (1080x1920, about 45 s, the default) takes 2-5 minutes; a
6-8 minute 1920x1080 video takes longer. From a terminal: `.venv\Scripts\python youtube_studio.py make "topic"
[--long]` (also `research`, `script`, `status`, `upload`).

**Why it never re-uses other people's videos.** YouTube demonetises channels that repurpose others' content without
significant original commentary, and channels of mass-produced, templated uploads (YouTube channel monetisation
policies, support.google.com/youtube/answer/1311392). So other videos are research only: their titles and view counts
show what's trending, and the facts come from web pages listed in sources.md. A transcript or link you hand over is
used as notes, never as the script, and no transcripts are downloaded. Every script goes through an overlap check
(shared 8-word runs with the research), is rewritten if it copies wording, and is refused if it still does. At most 3
videos a day (`JARVIS_STUDIO_DAILY_LIMIT`). Watch each video before uploading: your judgement is what makes the
channel yours.

**Free keys** in .env (JARVIS picks them up without a restart):
- `PIXABAY_API_KEY` for stock clips and photos: make a free account at https://pixabay.com, then open
  https://pixabay.com/api/docs/ while logged in: your key is shown under "Parameters". Footage is free to use under
  the Pixabay Content License; as Pixabay asks, searches are cached for 24 hours (data\pixabay_cache.json) and
  credits.md and the description name the creators. Pexels paused new API keys in November 2026; a `PEXELS_API_KEY`
  you already have still works as a second source. With neither key, scenes use AI-generated pictures
  (Pollinations; they carry a small watermark unless `POLLINATIONS_API_KEY` is set, and without that key the free
  service allows one picture about every 30 seconds, so a Short takes 5-7 minutes).
- `YOUTUBE_API_KEY` for trend research: in the JARVIS Google Cloud project enable **YouTube Data API v3**
  (https://console.cloud.google.com/apis/library/youtube.googleapis.com), then APIs & Services > Credentials > Create
  credentials > API key, restricted to that API. Google's free daily allowance is 100 searches and 100 uploads
  (each counts once), plus 10,000 units for everything else (a thumbnail is 50); "studio status" shows today's use.
  Without the key, ideas come from this week's web news.

**Uploading** happens only when you ask, and always as a **private** video; YouTube's altered or synthetic content
flag is set whenever AI-generated visuals were used, and the description says the narration is an AI voice. The first
upload opens Google's sign-in: choose the channel's account and allow "Manage your YouTube videos" (it uses the same
Desktop-app client as Gmail, so enable YouTube Data API v3 in that project first; the sign-in is kept encrypted in
data\youtube_token.json). To upload to a different channel, delete that file: the next upload asks for an account
again (your Gmail/Calendar sign-in is separate). You publish it yourself in YouTube Studio. Two Google limits: Google
may keep uploads from an API project it hasn't audited locked private (if you can't make one public, upload video.mp4
by hand in YouTube Studio), and custom thumbnails need a phone-verified channel (youtube.com/verify).
Set `JARVIS_STUDIO_CHANNEL` to the channel's @handle and each video ends on a "Subscribe for more" card with it,
and each description gets a link that opens YouTube's subscribe prompt (YouTube doesn't make links clickable in
Shorts descriptions, so the @handle is written out too).

**Autopilot** (`JARVIS_STUDIO_AUTOPILOT=on`): while JARVIS runs, it makes and uploads up to
`JARVIS_STUDIO_AUTOPILOT_PER_DAY` Shorts a day (default 3, never more than `JARVIS_STUDIO_DAILY_LIMIT`), the first
at or after each time in `JARVIS_STUDIO_AUTOPILOT_TIMES` (default 09:00,14:00,19:00) and at least
`JARVIS_STUDIO_AUTOPILOT_GAP` minutes apart (default 60), as
`JARVIS_STUDIO_AUTOPILOT_VISIBILITY` (public, unlisted or private; default public). For each one it picks a fresh
evergreen topic (no news, prices, advice or politics, nothing the channel already covered), writes the script (with
the originality check), has an editor pass check it for false or misleading claims (if it finds any, the script
is written once more and checked again), makes the video, checks its length and sources, then uploads it and
tells you (also on Telegram). Anything that fails a check is kept, not
uploaded. A failed try is tried again 15 minutes later (up to 6 failed tries a day); a script without sources
isn't made into a video; a video whose upload failed is uploaded on the next try instead of making another; after
a time JARVIS missed (laptop off or asleep) it catches up 20 minutes apart; and Windows is kept awake while a
video is being made. If the day's videos aren't all up by 20:00 JARVIS tells you, and the next day it says if
the day before fell short. Videos you make yourself don't count against the autopilot's. "Turn off the YouTube autopilot" stops it; "turn the autopilot back on" restarts it (only you can). From a
terminal: `.venv\Scripts\python youtube_studio.py autopilot [status|on|off|now]` (`now --no-upload` is a test run).
Without your review, mistakes can go out: watch the channel now and then, and remember that YouTube can demonetise
channels whose uploads look mass-produced. It only works while the laptop is awake with JARVIS running: on battery
Windows may put it to sleep after a few minutes, and closing the lid usually does, so keep it plugged in and open
around the upload times (a missed time is made up later the same day). During autopilot runs only cloud AI models
write and review, never the small local one. Each Short is 20-45 MB in the studio folder.

**Start when you open the laptop** (`JARVIS_STUDIO_AUTOPILOT_TIMES=open`): instead of fixed times, the day's
Shorts start the first time you use the laptop that day (unlocked, with a key press or mouse move; from 05:00, so a
late night doesn't count), one after another `JARVIS_STUDIO_AUTOPILOT_GAP` minutes apart (for example 30). If
JARVIS is running but nobody has used the laptop by 12:00, they start then anyway. Keep the laptop on for about
an hour and a half after you open it so all of them go up.

**The YouTube agent skill pack** ([github.com/Jakeschincariol/youtube-agent-skill](https://github.com/Jakeschincariol/youtube-agent-skill),
MIT, kept unchanged in `youtube-agent-skill\`; `yt_agent.py` connects it). Every English Short, the autopilot's
included, is written the way its yt-script, yt-package and yt-seo modes say: the writer adds five hook options off
the pack's 21 hook formulas, four other titles and three other thumbnail texts; the pack's hook scorer and title +
thumbnail linter keep the best (no number the script and notes don't have, and the overlap check still applies);
an opening that still scores weak gets one rewrite; the description's first line says what the viewer gets in the
words they'd search, and tags are the terms people type. `script.md` shows the scores.
`JARVIS_STUDIO_HOOK_CHECK=off` turns this off. The scores are a heuristic: a low one is a reason to look again, a
high one isn't a promise. You can also ask for the pack's eleven modes by voice or Telegram ("score these hooks",
"lint this title", "audit my channel", "chapters from this transcript", "where do people stop watching" with a
retention CSV from YouTube Studio, "plan my week", "reply to these comments"): the `youtube_coach` tool loads the
mode and runs its tools. They write and check only; they never publish. A voice profile ("write my voice profile")
is saved in `data\youtube_voice.md` and used by every mode and by the script writer.

**End-of-day extras** (`JARVIS_STUDIO_AUTOPILOT_TOPUP`, 0-3, default 0): from
`JARVIS_STUDIO_AUTOPILOT_TOPUP_AT` (default 21:00) the autopilot uses room the day left: up to that many more
Shorts on top of the regular ones and the daily limit, 30 minutes apart, each published as soon as it's made and
checked like the others. More uploads a day mean more risk of looking mass-produced; 0 turns it off.

**Old video files**: `video.mp4` of a video uploaded more than `JARVIS_STUDIO_KEEP_DAYS` days ago (default 7; 0
keeps them) goes to the Recycle Bin once a day. YouTube keeps the video, and the script, thumbnail, sources and
credits stay in the folder.

**Channel report**: every evening at `JARVIS_STUDIO_REPORT_TIME` (default 21:00; `JARVIS_STUDIO_REPORT=off`
stops it) JARVIS sends the channel's subscribers, views and most-watched videos, with the change since the
last report, to you and to Telegram. Ask "how many subscribers do we have?" for the numbers any time, or run
`.venv\Scripts\python youtube_studio.py stats`. It needs `JARVIS_STUDIO_CHANNEL` (the @handle) and
`YOUTUBE_API_KEY`, uses 3 of the 10,000 daily quota units, and sees public numbers only: past 1,000
subscribers YouTube rounds the count, and watch time or retention would need YouTube Analytics (a broader
Google sign-in).

**Paid AI video clips** are off. `ClipProvider` in youtube_studio.py is where one plugs in (median prices per clip on
arena.ai, Nov 2026: Hailuo 2.3 ~$0.34, Seedance 1.5 Pro ~$0.42, Wan 2.6 ~$0.45, Grok Imagine Video ~$0.56); none is
built in yet, and even with `JARVIS_STUDIO_PAID_CLIPS=on` the spend stops at `JARVIS_STUDIO_CLIP_CAP` dollars per
video. The studio needs FFmpeg (`winget install -e --id Gyan.FFmpeg`); JARVIS asks before installing it.

## What it can do
| Area | Examples |
|---|---|
| Answers | "what's the weather tomorrow?", "latest news on ISRO", "who won the match?", "summarise this page" (it searches and reads the web itself) |
| Apps & windows | "open Spotify", "close Chrome", "maximize Word", "what windows are open?" |
| Websites | "open YouTube" opens in the browser you're using (the one you last used, or just asked it to open); "open YouTube in Edge" picks one. With no browser open it uses `JARVIS_BROWSER` (e.g. `brave`) or the Windows default |
| Media | "play Believer on YouTube" (starts playing), "pause", "next song", "volume 40" |
| Files | "find my resume PDF", "what's in Downloads?", "make notes.txt on my desktop", "delete old.zip" (goes to the Recycle Bin) |
| System | "battery and RAM?", "install VLC", "what Wi-Fi am I on?", "lock the PC", "shut down" |
| Screen control | "click the search bar and type hello": it takes screenshots, clicks, types and checks the result |
| Memory | "my name is …", "I live in Chennai", "call me boss": it remembers across restarts ("forget that I …" to remove), and it learns lasting facts from your conversations by itself. "What did we talk about last month?", "what do you know about my exam?": every conversation is kept, with a summary of each day (see Memory, setup advice and self-review) |
| Automation advice | "what should I automate?", "recommend some routines": JARVIS Setup looks at what you ask often and when, and suggests routines, watchers, skills and connections, with the exact words to set each up |
| Self-review | "review your observations", "what have you noticed?": the task observer lists where JARVIS fell short (your corrections, repeated requests, errors, slow answers) and proposes fixes you approve |
| Routines | "remind me in 20 minutes to drink water", "every weekday at 9 give me a briefing with weather and news", "what routines do I have?" |
| Reading the screen | "what does this error say?", "click Save", "click the second Download button": Windows' built-in OCR reads the screen offline in a fraction of a second |
| Documents | "summarise notes.pdf", "what's in my resume.docx?", "read slides.pptx" (PDF, Word, PowerPoint, text) |
| Tell me when… | "tell me when the download finishes", "…when the battery is 80%", "…when the installer closes", "…when this page changes / says 'in stock'", "…when report.pdf appears" (each fires once; "what are you watching?", "stop watching") |
| Focus | "focus for 50 minutes", "start a pomodoro", "study mode until 6": distracting sites and games get minimised, messages are held until the end (calls still come through) |
| Languages | "speak Tamil", "Hindi mein baat karo", "speak English": it listens, answers and speaks in that language (Tanglish/Hinglish is fine). Also Telugu, Malayalam, Kannada, Marathi, Bengali, Gujarati. "Stop", "yes" and "no" work in Tamil and Hindi |
| Past conversations | "what did we talk about yesterday?", "what was that film you suggested last week?" (kept on this laptop, see Privacy) |
| Lectures & meetings | "record this lecture", "take notes of this meeting" … "stop recording": records the microphone and the laptop's own sound (online classes, Meet calls), transcribes as it goes and writes notes (summary, key points, deadlines, review questions, timestamped transcript) to Documents\JARVIS Notes with the audio. "What did the professor say about recursion?" searches every recording |
| Study tutor | "make flashcards from chapter3.pdf pages 10-25", "…from my last lecture", "…on the French Revolution", "quiz me": asks out loud, judges your answer and schedules each card (spaced repetition: missed ones come back in 10 minutes, known ones after days, then weeks). "How am I doing?" gives progress, weak topics and your streak. Decks are also saved as Markdown in JARVIS Notes |
| Look at this | "what am I holding?", "read this label", "how do I look?": one webcam photo for the AI to look at (not saved) |
| What song is this? | listens ~10 s to what's playing on the laptop (or the room, through the microphone) and names it (Shazam; only an audio fingerprint is sent) |
| Interpreter | "interpret between me and him in Tamil", "translate my conversation to French": JARVIS listens continuously and says each sentence in the other language, both ways, in a native voice, until "stop interpreting". Indian languages, French, Spanish, German, Arabic, Japanese, Chinese and more |
| Gestures | "turn on gestures": ☝ index finger up = listen, ✋ open palm = stop talking / pause, 👍 👎 = volume, ✌ = next track, 🤟 = previous, swipe your hand = next/previous slide. Off until you ask; never answers a yes/no confirmation |
| Pictures | "draw a dragon flying over Chennai", "make me a wallpaper of a misty forest and set it": saved in Pictures\JARVIS; "set this picture as my wallpaper" |
| Clipboard history | "what did I copy earlier?", "copy the link from before again", "find the address I copied": the last 30 copies, in memory only (passwords and anything a password manager marks private are skipped) |
| Screen time & health | "how much screen time today / this week?", "turn on eye breaks" (20-20-20 reminders), "turn on posture checks" (webcam; sit up straight when you turn it on) |
| Deadlines | "any deadlines in my email?", "add: physics record due 5 December", "I've submitted the DBMS assignment": reminders 3 days before, the day before and on the day; "check my email for deadlines every morning" to make it automatic |
| New skills | "learn to tell me where the ISS is", "make a skill that converts my clipboard to uppercase": the AI writes it, JARVIS checks it for anything dangerous and tells you what it does and touches, and adds it **only after you say yes**. Skills live in `skills\`, run in a separate process with a time limit; "what skills have you learnt?", "remove the ISS skill" |
| Find files by what's inside | "find the PDF about normalisation", "where's my bonafide certificate?", "the notes that mention photosynthesis": searches inside PDFs, Word, PowerPoint, Excel, text and code files and photos of pages in Desktop, Documents, Downloads and Pictures (a local index, built slowly in the background) |
| Scan with the webcam | hold a page up and say "scan this" (or "scan this as physics record"): a straightened, clean PDF in Documents\JARVIS Scans; "add another page" for the next one |
| Rewrite selected text | select text in any app and say "fix the grammar", "make this formal", "shorter", "translate this to Tamil": it's replaced in place (Ctrl+Z undoes it). "Reply politely to this" puts a draft reply on the clipboard |
| Tidy Downloads | "tidy my downloads" (loose files into Documents, Images, Installers...; "undo the tidy"), "find duplicate downloads" / "remove the duplicates", "clear old installers": removals go to the Recycle Bin |
| Expenses | "spent 200 on lunch", "where did my money go this month?", "how much on food this week?", "set a food budget of 4000", "check my email for payments" (bank/UPI alerts, only when asked) |
| Intruder alert | "turn on intruder alert": if someone uses the laptop while it's locked and doesn't unlock it within 40 s, a webcam photo goes to your phone |
| Find my laptop | from Telegram: "where's my laptop?" (map link + webcam photo + screenshot), "lock my laptop", "sound the alarm" |
| Briefing | the first time you use the laptop each morning: weather, first class/event, deadlines due today or tomorrow, low battery. "Brief me" any time. After two hours without a break, one quiet nudge to stretch ("turn off the break nudge") |
| Deep think | "think carefully: which of these two phone plans is cheaper over a year?", hard maths, logic puzzles, plans: up to three AI models work on it at the same time and one cross-checks their answers (slower, about half a minute) |
| Data analysis | "analyse my expenses sheet", "which subject did I score best in marks.xlsx?", "chart my attendance by month": real calculations on CSV, Excel and JSON files (pandas), charts open on screen and are saved in Documents\JARVIS Analysis |
| Background research | "research the best laptops under 60k in the background", "look into B.Tech scholarships and tell me later": up to three jobs run while you carry on talking; each report is saved in JARVIS Notes and you're told when it's done ("what are you working on?", "read me the laptop report", "cancel that job") |
| Voice & sounds | "which voices do you have?", "let me hear Thomas", "use the Thomas voice", "speak a bit deeper", "turn on the voice effect" (a subtle film-style AI colour), "turn off the sounds" (HUD chimes) |

### Messages and calls
| You say | What happens |
|---|---|
| (nothing) | When a message arrives (WhatsApp, Telegram, SMS, or Snapchat, Instagram and others copied from your phone by Phone Link), JARVIS says who and where, once: "Message from Mom in WhatsApp." Several at once: "Messages from Mom in WhatsApp and Pani in Snapchat." The same person in the same app isn't announced again for 3 minutes (Snapchat sends several notices per message), and "is typing" notices are skipped. The words are read only when they sound urgent ("call me", "emergency"...); ask "what did Mom say?" for the rest. It then listens a few seconds for your reply. Group chats are not announced (`JARVIS_ANNOUNCE_MESSAGES=all` announces them too, `off` stops it); you can still ask about them. Quiet hours apply. |
| "Read my messages" / "any unread WhatsApp chats?" | Lists new messages, or every unread WhatsApp chat with its latest message. |
| "What did Mom say?" | Opens that WhatsApp chat and reads the latest messages. |
| "Reply: I'll be there by 8" / "tell Ravi I'm running late" | Opens the chat in WhatsApp, types the message and reads it back: "Sending to Ravi on WhatsApp: I'm running late. Say stop to cancel." It sends after about 3 seconds unless you say **stop** (or "no", "wait", or press Esc). Say **"send it"** to send at once; say a change ("make it 9 instead") and it cancels and redoes it. |
| "Text Mom I'm on my way" (SMS) / "phone call to 98765 43210" | Goes through **Phone Link**, so your phone must be linked (Phone Link app on the PC + Link to Windows on the phone). |
| "Call Bro" / "video call Mom" | WhatsApp voice or video call, announced first with the same chance to say stop. |
| "Handle my messages" / "answer my calls" / "answer for me, I'm in class" | **Answering mode** (below): JARVIS replies to your direct messages and answers your calls until you say "stop answering for me". |
| "Call Ravi and tell him I'll be late, and ask if tomorrow still works" | JARVIS places the call and **does the talking itself**, in his language, then tells you what he said. |
| "What did they say on that call?" / "what did you reply?" | The last call's summary and transcript, or the replies JARVIS sent. "Don't answer for Ravi" leaves someone out. |

How it works: new messages come from Windows' own notifications (so WhatsApp, Telegram and Phone Link must be
allowed to show notifications); WhatsApp is driven through WhatsApp Desktop on this PC. JARVIS checks that the chat
it opened is the one you meant before typing, and stops if anything looks wrong. Message text is kept only in memory
while JARVIS runs, never in its log; it is sent to the AI service only when you ask JARVIS to read or reply.
For names WhatsApp doesn't know, tell JARVIS the number once ("Mom's number is 98765 43210") and it remembers it.
Telegram and Instagram replies aren't automatic yet: JARVIS can still do them by controlling the screen.

### Answering for you
Turned on only when you say so ("handle my messages", "answer my calls", "answer for me"), and off with "stop
answering for me".
- **Messages** (WhatsApp and SMS, one-to-one chats only, never groups: before replying it opens the chat and checks no one else is in it; bank, OTP and shop messages are ignored): JARVIS
  waits a few seconds for the person to finish typing, reads the recent chat, and sends a short, normal reply in
  their language and script (Telugu, Telugu in English letters, English, mixed...). It never agrees to plans, money
  or favours and never shares personal details; it says it'll get back to them. If someone asks whether it's a bot,
  it says honestly that it's an automatic reply. It doesn't type while you're using the laptop, and stops after 5
  replies an hour to one person so you can take over. Each reply is sent to your phone (Telegram).
- **Calls** (phone calls through Phone Link, and WhatsApp calls): JARVIS lets it ring about 6 seconds (so you
  can still answer yourself; `JARVIS_CALL_ANSWER_AFTER`), picks up, listens to the caller's first
  words to tell their language (`JARVIS_CALL_LANGUAGES=telugu,english`), says "Hello, this is JARVIS, an assistant
  answering this phone" in that language, answers simple questions, takes a message, says goodbye and hangs up,
  then sends you a summary. It always says it's an assistant and never pretends to be you. While it's on a call
  its own ears and room voice are paused; "hang up" ends the call. It never answers **video** calls (that could
  turn the camera on): it tells you instead. Ordinary phone calls only ring on the laptop when Phone Link is set
  up for calls (Phone Link > Calls, which pairs the phone over Bluetooth); WhatsApp calls ring in WhatsApp Desktop.
  JARVIS spots a call from its notification, or (when the notification doesn't look like one) from the Accept
  button of the ringing call on screen.
- Calls come first: while something is ringing or JARVIS is on a call, message replies wait; urgent-sounding
  messages are replied to (and read out) before the others.
- Phone Link's copies of your phone's notifications (WhatsApp, Snapchat, shops, payments...) are never answered:
  they don't say which chat they came from. Replies come from WhatsApp Desktop's own notices and Phone Link's SMS.
- Calls need **VB-Audio Virtual Cable** (free, https://vb-audio.com/Cable/): during the call JARVIS makes "CABLE
  Output" the default microphone so its voice goes into the call, and switches your microphone back afterwards.
  It hears the caller through the laptop's own sound, so keep the volume up and use the speakers, not Bluetooth
  earphones, while it answers.

### Proactive alerts (it speaks up by itself)
Battery low/critical, battery fully charged, CPU pegged for minutes (names the culprit), memory almost full, disk
nearly full, internet lost/restored. Alerts only *inform*: JARVIS never acts unless you ask. Set quiet hours with
`JARVIS_QUIET_HOURS=23-7`.

### Quiet while you watch or play
While you're watching a video, listening to music or playing a game, JARVIS doesn't interrupt. It counts as playing
when another app on the laptop makes sound for a couple of seconds (a notification ding doesn't count), when a
full-screen app or game is in front, when music or a video plays on your phone or a game is open on it (when JARVIS
is linked to the phone), and for a minute after you ask JARVIS to play something ("play some music", "put on
YouTube"), so it's quiet before the sound even starts. It stays quiet through short silent moments, until 30 seconds
after the sound stops. The window's status line shows "QUIET WHILE PLAYING".
- New messages, background notices, break reminders, briefings and scheduled results wait: when the playing stops,
  JARVIS says them in one short catch-up ("While you were busy: messages from Mom in WhatsApp and Pani in
  Snapchat."). They're in the window straight away, and aren't copied to Telegram meanwhile (unless the laptop is
  locked).
- What you ask still gets an answer, but JARVIS doesn't keep listening afterwards, and voices that don't sound like
  yours (the video's) are ignored, so it doesn't answer the TV.
- Incoming calls, reminders you set and critical alerts (battery about to die) still speak.
- `JARVIS_QUIET_WHILE_PLAYING=off` turns it off.

## Your phone: Telegram remote
Control JARVIS from anywhere through your own private Telegram bot:
1. In Telegram, message **@BotFather**, send `/newbot`, choose a name, and copy the token it gives you.
2. Paste it in `.env` as `TELEGRAM_BOT_TOKEN=…` and restart JARVIS. Its window shows a pairing code.
3. Send `/pair <code>` to your bot. From then on the bot obeys only that chat; anyone else is ignored
   (`/unpair` to undo).

Then anything you send (text or a voice note) is a command, as if you'd said it, and the reply comes back in the
chat. The "say stop to cancel" read-back and yes/no questions come to the chat too, and you answer by replying.
When you've left the laptop (no keyboard or mouse for 10 minutes, or it's locked), alerts, reminders and "new
message from …" notices are sent to your phone. They say who wrote, not what. "Send me resume.pdf" and "send me a
screenshot" deliver files.

## Control your Android phone
"Open Instagram on my phone", "on my phone, send 'on my way' to Mom on WhatsApp", "what's the last notification on
my phone", "play lo-fi music on YouTube on my phone": JARVIS works the phone itself over Wi-Fi. A phone agent reads
the screen as a list of buttons and text (and looks at a screenshot when that isn't enough), taps, types, scrolls
and opens apps, checks each step worked, and tells you the result. The screen steps show in the window as 📱 lines;
say "stop" to stop it. It knows your phone's apps by name (`data/phone_apps.json`, refreshed daily).

**Quick controls** happen at once, without reading the screen: "what's my phone's battery?", "turn on Bluetooth on
my phone", "Do Not Disturb on my phone", "phone brightness 40", "phone volume 60", "put my phone on vibrate",
"flashlight on", "auto-rotate off", "open my phone's display settings", **"lock my phone"** and **"unlock my
phone"**, "pause the music on my phone" / "next song", "read my phone's notifications", "set an alarm on my phone
for 6:30", "start a 10 minute timer on my phone", "send my phone's screen to the laptop", "copy the last photo from
my phone" (or the last screenshot: both land in Pictures\JARVIS\Phone), and "send resume.pdf to my phone" (it goes
to the phone's Download folder). Ring mode: phones that don't allow switching it directly (like TECNO's) get their
Sound settings opened instead; Do Not Disturb always works. Wi-Fi and airplane mode are never switched (that would
cut JARVIS off from the phone), and taps on those switches ask you first. JARVIS also tells you once when the
phone's battery drops to 15% (and isn't charging), and when it's fully charged.

**Ordering** food, shopping and rides: "order a medium Margherita from Domino's on Swiggy", "add a USB-C cable
under 300 rupees to my Flipkart cart", "book a Rapido bike to the station". The agent searches, picks, fills the
cart and checks the address, and stops at the final **Place order / Pay / Book** tap to ask you, saying the total
it sees on the screen ("tap Place order in Swiggy (total on the screen: ₹349)?"): nothing is bought without your
yes. Cash on delivery or a payment method saved in the app is fine; it never types card numbers, CVV, UPI PINs or
one-time codes and never opens payment apps, so if paying needs those it tells you the order is ready for you.

**Games**: "play chess against the computer on my phone", "play a game of Ludo", "play 2048". Turn-based games and
puzzles work: the agent looks at a screenshot after every move (with a grid, so it can point at squares), thinks,
and taps, for up to 150 steps. It plays against the computer, offline or friends you name, never ranked or online
matches against strangers (a bot playing for you there is cheating and can get the account banned), and never
spends money in a game. Fast real-time games (Free Fire, racing, runners) need reflexes a move every few seconds
can't give: JARVIS can open them and work their menus, but not play a match.

**Unlocking** needs the phone's PIN, saved once on the laptop: run `.venv\Scripts\python.exe jarvis.py
--set-phone-pin` and type it (hidden). It's stored encrypted to your Windows account (`data/phone_pin.bin`), typed
on the phone only when your own words at the laptop (voice or typing) say "unlock" — never from Telegram, the phone
app, routines or other voices — and tried once (a wrong PIN isn't retried). It never goes to the AI or the log.
Patterns and passwords aren't supported. Run the same command and leave it empty to remove the PIN.

It uses Android's **Wireless debugging** and [mobile-mcp](https://github.com/mobile-next/mobile-mcp) (free,
open source), both kept in `data/` (`data/android/platform-tools`, `data/mobile-mcp`). One-time setup:
1. On the phone: Settings > About phone > tap **Build number** 7 times (turns on Developer options).
2. Settings > System > Developer options > turn on **Wireless debugging** (same Wi-Fi as the laptop).
3. Run `.venv\Scripts\python.exe jarvis.py --pair-phone`, tap **Pair device with pairing code** on the phone and
   type the code it shows (each pairing box has a new code: use the one that's open).
4. That's it. After the phone restarts, turn Wireless debugging on again: JARVIS finds its new port by itself
   (it remembers the phone's address in `data/phone.json`; on phones that don't announce the port, like TECNO's,
   finding it takes about 20 seconds the first time).

Rules: payment, banking, trading and crypto apps, and apps holding passwords, sign-in codes or ID documents
(authenticators, DigiLocker, Aadhaar, PAN), are off limits: you do those. Taps on buttons that pay, delete, reset,
sign out or block always ask you first (and paying, ordering or booking says the total), and send, post or call ask
unless that's what you asked for. A phone task stops after 40 steps (150 for a game), runs one at a time, and a word
or two overheard (a name, "listen") never starts one. Only your voice can use it. `JARVIS_PHONE=off` turns it off.

### JARVIS on your phone
A JARVIS app for the phone's home screen: tap the orb and talk (or type), and JARVIS answers on the phone in its
own voice; yes/no questions and the "stop" countdown before a message is sent come up as buttons there. The laptop
serves it on 127.0.0.1 only and the phone reaches it through the debugging link (`adb reverse`), so nothing is
opened to the Wi-Fi, and a key (`data/phone_app_key.txt`) keeps other apps on the phone out. It works while the
phone is on the same Wi-Fi as the running JARVIS; elsewhere, use the Telegram bot. To install it, run
`.venv\Scripts\python.exe jarvis.py --phone-app` (it opens in Chrome on the phone), then ⋮ > **Add to Home
screen**, and allow the microphone the first time. `JARVIS_PHONE_APP_PORT` changes its port (47660). There is no
"Hey Jarvis" wake word on the phone: a web app can't listen in the background.

## JARVIS Cloud: works while the laptop is off
A free script in your own Google account (Google Apps Script, `cloud/Code.gs`) that takes over your **same
Telegram chat** about 3 minutes after the laptop is shut down, asleep or offline (straight away when you quit
JARVIS), and hands it back when JARVIS starts again. From your phone you can then:
- get files and photos: "send me my DBMS notes", "photos from Saturday", "the second one" (from Google Drive);
- ask what's on today, your deadlines, the weather, or any quick question (Gemini, your free key);
- still get the morning briefing (7 am) and deadline reminders (8 am).
It can't control the laptop or reach files that aren't in Google Drive, so install **Google Drive for desktop** and
choose the folders to keep in the cloud (e.g. Documents, Pictures, JARVIS Notes). Setting it up, once:
`python cloud.py deploy` (sign in to Google when the browser opens; it may ask you to turn on the Apps Script API
at https://script.google.com/home/usersettings), open the link it prints once and allow access, then
`python cloud.py setup`. "Is the cloud connected?" checks it.

## Email and calendar (read-only)
"Any new emails?", "read the one from the bank", "what's on tomorrow?", morning briefings, and "Team meeting starts
in 10 minutes" alerts (`JARVIS_CALENDAR_ALERTS`). JARVIS only reads: it never sends, deletes, labels or marks mail
as read, and never changes your calendar.

### Connect with Google sign-in (recommended, no app password needed)
Make your own free sign-in "client" once (about 5 minutes; it stays yours, nobody else uses it):
1. Open https://console.cloud.google.com/projectcreate, signed in with the Google account you want JARVIS to read.
   Name the project **JARVIS** and press *Create*.
2. With the JARVIS project selected at the top, turn on the two APIs (press *Enable* on each):
   https://console.cloud.google.com/apis/library/gmail.googleapis.com and
   https://console.cloud.google.com/apis/library/calendar-json.googleapis.com
3. Open https://console.cloud.google.com/auth/overview > *Get started*: app name **JARVIS**, your email as the
   support and contact email, audience **External**, agree, *Create*.
4. *Audience* > **Publish app** > *Confirm*. (Left in "Testing", Google signs JARVIS out every 7 days.)
5. *Clients* > *Create client* > application type **Desktop app**, name JARVIS > *Create* > **Download JSON**.
   The `client_secret_….json` file lands in Downloads; JARVIS finds it there by itself.
6. Say **"connect my Google account"**. Google's sign-in page opens in your browser: sign in there (JARVIS never
   sees your password). Google warns that it *hasn't verified this app*: that's because the app is your own, so
   choose *Advanced* > *Go to JARVIS*, tick the Gmail and Calendar read permissions, and *Continue*.

The sign-in token is stored in `data/google_token.json`, encrypted with your Windows login, so it is useless on
any other PC. "Disconnect my Google account" revokes it. A college or work account may say *Access blocked* (its
admin doesn't allow personal apps): use your personal Gmail instead.

### Or without Google sign-in
- **Email by app password**: turn on 2-Step Verification, create an app password at
  https://myaccount.google.com/apppasswords, and put `EMAIL_ADDRESS=` and `EMAIL_APP_PASSWORD=` in `.env` (never
  your normal password). Other providers: set `EMAIL_IMAP_HOST`.
- **Calendar by link**: Google Calendar > Settings > your calendar > *Integrate calendar* > "Secret address in
  iCal format"; put it in `.env` as `CALENDAR_ICS_URL=` (Outlook can publish an .ics link too).

## Voice ID: only your voice gives orders
JARVIS recognises your voice on the laptop itself, in about 60 ms per command. With the default
`JARVIS_VOICE_ID=actions`, someone else can ask it questions and have it do simple harmless things (music, videos,
volume, web searches), but it won't do anything else for them (apps, files, messages, calls, settings, reminders)
and won't share what it knows about you; their "yes" doesn't approve anything either. If it mistakes you for
someone else, say it again a little closer to the microphone.
`strict` ignores other voices; `off` turns the check off. Typed commands, routines and your Telegram chat always
count as you.
The thorough way to teach it your voice: say **"record my voice again"** (or run `.venv\Scripts\python.exe
voice_enroll.py`). A window guides you through about 25 short recordings (wake words, commands, questions, names and
numbers, reading, Telugu and mixed, soft, loud and fast speech, a bit of free talk; about 5 minutes; any can be
skipped), leaves out any that don't match the rest (a cough, background noise), and JARVIS switches to the new
voiceprint at once. The recordings stay in data/voiceid/enroll/, the previous voiceprint in profile.old.npz.
Quicker: say **"learn my voice"** and it learns from your next few commands. It also learns from the voice check
recordings, and keeps adapting as you use it. "Forget my voice" resets it. If it doesn't recognise you, record your
voice again, or lower `JARVIS_VOICE_ID_THRESHOLD` (default 0.45).

## Auto-lock and welcome back
- **"Turn on auto-lock"**: when nobody has touched the keyboard or mouse for a minute, JARVIS glances through the
  webcam (a few frames every 20 seconds, nothing saved, all on the laptop). If nobody's there for 2 minutes
  (`JARVIS_PRESENCE_LOCK_MINUTES`), it locks Windows. It never locks while sound is playing (a film in a dark room)
  or while another app is using the camera. Off until you ask; "turn off auto-lock" stops the camera checks.
- **Welcome back**: when you return after 5+ minutes away, it greets you and sums up what you missed: messages and
  calls (who, not what), reminders and alerts. No camera needed. "Turn off welcome back" to stop it.

## Memory, setup advice and self-review

**It remembers everything.** Every conversation with you is kept on the laptop for good
(`data/conversations.jsonl`; `JARVIS_HISTORY_DAYS=N` keeps only the last N days). The memory keeper
(`memory_keeper.py`) reads new conversations while JARVIS is idle (after 10 new exchanges, or 3 hours after the
oldest unread one) and keeps what's worth knowing months later: facts about you, the people in your life, plans and
dates, projects, decisions, likes and dislikes go to memory, marked "learnt", and a fact that has changed replaces the
old one. It also writes a short summary of each day (`data/journal.json`), so "what did we do in October?" has an
answer. The conversations from before the keeper existed are read too, a batch at a time. Each time you speak, older
exchanges that share uncommon words with what you said come along to the AI, so JARVIS picks up a thread from weeks
ago without being asked. With many facts, the prompt carries the ones you told it, those that match what you just
said and the newest; "search_past_conversations" searches all of them. It never saves passwords, PINs, codes or
card, bank, ID or phone numbers. `JARVIS_MEMORY_KEEPER=off` stops the learning; "forget that ..." removes a fact.

**Headroom** ([github.com/chopratejas/headroom](https://github.com/chopratejas/headroom), Apache 2.0, `squeeze.py`)
packs big tool results into fewer tokens before they go to the AI: a JSON list becomes a compact table (about 60%
fewer tokens) with every row kept. It is lossless (its "agent" mode: nothing is ever dropped); logs, web pages and
phone screens go as they are. It runs on the laptop, sends nothing and writes nothing to disk. `JARVIS_HEADROOM=off`
turns it off.

**JARVIS Setup** (adapted from Anthropic's Claude Code Setup plugin, Apache 2.0, in `jarvis-setup-skill\`;
`setup_advisor.py` connects it). "What should I automate?": it builds a usage profile on the laptop (requests you
repeat, how often and at what time, the tools used most, what's already set up) and recommends the top one or two
routines, watchers, learnt skills, connections and settings, each with the evidence and the exact words to set it up.
It only recommends; you pick.

**Task observer** (adapted from Task Observer, "One Skill to Rule Them All", by Eoghan Henn, CC BY 4.0, in
`task-observer-skill\`; `task_observer.py`). JARVIS notes where it fell short: you correct it ("no, I meant..."), you
say the same thing again, a tool fails, no model answers, or a request gets stuck or takes over 20 s
(`data/observations.jsonl`). "Review your observations" groups them and proposes small fixes, each with its evidence;
nothing changes until you say yes. Fixes JARVIS can make itself (a fact, a routine, a watcher, a skill) it makes with
its normal tools; code changes go to `data/observer_report.md` for Claude Code. `JARVIS_TASK_OBSERVER=off` turns it
off.

## Character, feelings and Ultron

**A Claude-like character.** JARVIS is told to be brilliant, curious, warm and honest: it says when it isn't sure
instead of making things up, disagrees politely when you're about to make a mistake, and does real work well (essays,
emails, code, maths, explanations), putting the full text on screen and saying a one-sentence summary aloud.

**Exact answers: run_python** (`code_runner.py`, like Claude's analysis tool). For maths, statistics, money, dates,
units, a simulation or a CSV you name, JARVIS writes a short Python program and runs it instead of guessing: "what's
18% interest on 2.4 lakh over 3 years, compounded monthly?". It may only calculate (the standard library's maths,
text and data modules, numpy, pandas, scipy) and read files; anything that would write, delete, open programs, go
online or touch the mouse or keyboard is refused before it runs. 20 seconds at most, in an empty temporary folder.
`JARVIS_RUN_PYTHON=off` turns it off.

**Emotional intelligence** (`empathy.py`). JARVIS notices how you sound from your words: stressed, sad, angry or
frustrated (also when you correct it twice in a row), tired, unwell, lonely, happy or grateful. It answers to match:
calm and short when you're stressed, warm when you're low, celebrating your wins, no jokes when you're upset, a
friend rather than a therapist. If the same low mood shows up on several days in a week, it gently mentions it once.
The memory keeper notices coming events (an exam, an interview, a match, a doctor's visit), and afterwards JARVIS asks
how they went, once, without being asked. If you ever say something that sounds like you might hurt yourself, it
stays with you, takes it seriously and gives a helpline (`JARVIS_HELPLINE`; default Tele-MANAS 14416, free and 24x7,
or 112); this part is always on. `JARVIS_EMPATHY=off` turns the rest off. Moods are kept as a word and a time only
(`data/moods.jsonl`), never what you said.

**Ultron: JARVIS when the internet is gone** (`persona.py`). When the connection monitor sees the internet drop,
JARVIS hands over to ULTRON: the offline brain answers in a cold, theatrical machine voice (Piper's Alan, deeper and
metallic), the orb, title and log turn red, and he announces the takeover ("JARVIS has gone dark. I am Ultron...").
He is a character, not a change in what's allowed: utterly loyal to you, never threatening, and every rule, permission
and privacy promise still applies; the wake word is still "Jarvis". When the internet is back, he says "Ultron
standing down. JARVIS is back." and everything returns to gold. Guests always get plain JARVIS.
`JARVIS_ULTRON=off` keeps JARVIS offline too.

## Permissions — "if I ask, do it; if I don't, don't"
Default `JARVIS_CONFIRM=commanded`:
- Anything **you** ask for (spoken or typed, or a routine you set up) runs with **no popups**.
- JARVIS **never** acts on its own initiative; it may suggest, then waits for your yes.
- Only irreversible system-level actions still need a spoken or clicked "yes": wiping or formatting disks, permanent
  deletes (normal deletes use the Recycle Bin), turning off security protections, editing system registry keys,
  running scripts downloaded from the internet. A misheard command there couldn't be undone. Only a short, clear
  "yes" counts, so background chatter can't approve anything.
- `JARVIS_CONFIRM=always` asks before everything. `JARVIS_CONFIRM=never` never asks.
- Overwritten files are backed up to `data/backups/`. Emergency stop for mouse automation: slam the mouse into a
  screen corner.

## Free AI keys (the more you add, the more reliable it gets)
JARVIS chains free providers and switches automatically when one is busy or rate-limited:

| Provider | Free? | Why | Get a key |
|---|---|---|---|
| Google Gemini | Yes, no card | Main brain (Gemini 3.1 Flash Lite: fast and steady, big free allowance); can see the screen. One key also gives a reserve model (Gemini Flash Lite, also fast, with its own free daily quota) and a smarter but slower backup (Gemini Flash, ~20 free requests a day) | https://aistudio.google.com/apikey |
| Groq | Yes, no card | Very fast backup brain, a backup that can see the screen (Qwen), and backup speech recognition (Whisper) | https://console.groq.com/keys |
| OpenRouter | Yes (~50 requests/day) | Last-resort backup | https://openrouter.ai/keys |
| Mistral | **No longer free** (paid plans only since November 2026) | Optional backup if you already pay for it | https://console.mistral.ai/api-keys |
| OmniRoute | Yes (free, runs on this laptop) | One address for many providers' free tiers, with its own fallback between them | see below |

Order JARVIS tries: Gemini 3.1 Flash Lite → Gemini Flash Lite → Gemini Flash → Groq → Groq Qwen → Mistral (if paid) → OmniRoute
→ OpenRouter → the offline brain on this laptop. While it is working with a screenshot it tries the models that can see first.
If a model hasn't answered within 2 s, JARVIS also asks another one and uses whichever answers first
(`JARVIS_HEDGE_SECONDS`); the backups that have answered quickest lately are asked first. A backup that fails is skipped for a while and the next one is asked straight away, so one hung
or overloaded model can't hold up a reply; an overloaded model is not retried, the next one answers instead. Gemini
Flash is never asked just for speed, so its few free requests are kept for real failures.

Paste them after the `=` in `.env` (`GROQ_API_KEY=`, `OPENROUTER_API_KEY=`) and restart JARVIS.

**OmniRoute** (free gateway, installed with `npm install -g omniroute`; its settings are in `%USERPROFILE%\.omniroute\.env`,
set so only this laptop can reach it and every request needs a key). JARVIS starts it by itself once
`OMNIROUTE_API_KEY` is in `.env`; to set it up the first time run `omniroute serve` and open http://localhost:20128:
1. Choose the dashboard password in the first-run wizard.
2. Add providers you sign up for yourself with free API keys. Don't add the "no key needed" pools or subscription
   logins: JARVIS's requests can contain your messages, so they should only go to providers you have an account with.
3. Make a combo named `jarvis` from those providers (fallback order), and an API key.
4. Put the key in JARVIS's `.env` as `OMNIROUTE_API_KEY=` and restart JARVIS (`python jarvis.py --quit`, then
   start_jarvis.bat). The log then says "OmniRoute ready".
Voice output uses Microsoft's free neural voices (edge-tts); weather uses Open-Meteo; news uses Google News RSS;
web search uses DuckDuckGo. None of those need keys.

## Offline mode (no internet)
When the internet drops, JARVIS says so and keeps working on this laptop alone:

| Part | Online | Offline |
|---|---|---|
| Brain | Gemini / Groq / OpenRouter | **Qwen 3.5 4B** on the GPU through [Ollama](https://ollama.com) (about 4 GB of graphics memory, answers in 1–4 s) |
| Hearing you | Google speech recognition, Groq Whisper | **Whisper small** on the CPU (about 1.5 s per command) |
| Voice | Microsoft neural voice | **Piper** "Alan" neural voice on the CPU (natural, British; Windows voice for other languages) |
| Wake word | Offline already | Offline already |

- It switches by itself: the moment a request can't reach the internet, and when the connection monitor sees the
  drop (it then loads the offline brain in advance). When the connection is back, it says so and goes back online.
- Offline, JARVIS becomes **Ultron** (red, deeper voice, see "Character, feelings and Ultron");
  `JARVIS_ULTRON=off` keeps JARVIS.
- The offline brain is also the last backup when every online AI is busy or out of free quota.
- Offline, it can still do everything on the laptop: apps, windows, files, media, volume, reminders, memory and
  general-knowledge answers. Web search, weather, news, YouTube and messages need the internet, and it says so.
  Reading the screen works, but a 4B model gets more wrong, so screen control is less reliable.
- Small models sometimes do things nobody asked for, so the offline brain has a stricter rulebook: it can only
  change volume, media, power, windows, files or routines when your words ask for that kind of change, it only
  saves memories you state yourself, and it must answer after 8 tool steps.
- `JARVIS_TTS=piper` uses the offline voice all the time; `JARVIS_PIPER_VOICE` picks another voice from
  [Piper's library](https://huggingface.co/rhasspy/piper-voices) (e.g. `en_US-ryan-high`).
- Recordings are transcribed on the laptop when offline (or always, with `JARVIS_RECORDER_STT=local`).
- Setup: **setup.bat** downloads both offline models (about 3.3 GB for the brain, 470 MB for speech) if Ollama is
  installed (`winget install Ollama.Ollama`). By hand: `ollama pull qwen3.5:4b`, then
  `ollama create jarvis-local -f models\jarvis-local.Modelfile` (the same model with room for JARVIS's tools).
  JARVIS starts Ollama itself if it isn't running.

## Privacy
Everything new stays on the laptop unless you ask: voice ID, OCR, auto-lock, gestures, posture checks, screen time
and the conversation archive run locally.
- **Recordings**: the audio is transcribed by Groq's Whisper (or on the laptop offline) and the transcript summarised
  by the AI; notes and audio are saved only in Documents\JARVIS Notes. Tell people on a call that you're recording.
- **Camera**: only used when you turn on auto-lock, gestures or posture checks, or say "look at this". Frames are
  never saved; only a "look at this" photo is sent to the AI.
- **Screen time** keeps app names (and well-known sites by name), never window titles, for 60 days in
  `data/screentime` ("delete my screen time history"). **Clipboard history** is never written anywhere.
- **Deadlines**: email is only scanned when you ask, or every morning if you turn that on; it reads the subject and
  first lines of recent emails mentioning deadlines, exams, fees etc. and sends them to the AI to find the dates.
- **Expenses** stay in `data/expenses.json`. "Check my email for payments" sends the subject and first lines of
  recent bank/UPI alerts to the AI to read the amounts; nothing else is sent.
- **Phone control**: while a phone task runs, the phone's screen (as text, or a screenshot when needed) goes to
  the AI, like the laptop's screen does; the log keeps only sizes, and typed text and tapped names show only as
  their length. Quick controls and unlocking read nothing from the screen; "read my phone's notifications" sends
  their text to the AI when you ask, like reading messages does. Photos, screenshots and files moved between the
  phone and the laptop go straight over the debugging link, never to the AI. The phone app's words go to JARVIS's
  AI like spoken ones, and the phone's own speech recognition (Google's, in Chrome) hears them first.
- **File search**: the index (`data/file_index.db`) stays on the laptop; when you search, the names and short
  matching snippets of the files found go to the AI so it can answer. **Rewriting** sends the selected text to the AI.
- **Scanner, intruder alert, find my laptop**: the webcam is used only when you ask for a scan, when someone
  touches the locked laptop (intruder alert, if on) or when you ask where it is; photos go only to your own
  Telegram. Without Windows location, the rough position comes from ipinfo.io (it sees only the internet address).
- **Answering for you** (only while you've turned it on): the text of new direct messages and the chat's recent
  messages go to the AI to write the reply; on calls, what the caller says is sent to Groq to turn into text, the
  conversation goes to the AI, and JARVIS's voice comes from Microsoft's online voice service. If a caller asks
  for current information (the weather, news, a fact), a short search for it goes to the web search or weather
  service (never anything about you). Replies, call
  summaries and transcripts go only to your Telegram; nothing is written to disk except the on/off settings and the
  people to leave out, and the log records only counts. People you call or who call you are told they're talking
  to an assistant; tell them if you'd rather they knew in advance.
- **Markets**: only the share names or symbols you look up go to Yahoo Finance. Your watchlist, alerts, holdings
  and the paper account stay in `data/market.json`.
- **Upstox** (only if you connect it): you sign in on Upstox's own page; JARVIS keeps only the day's sign-in token,
  encrypted with your Windows login (DPAPI), in `data/upstox.json`, and talks only to Upstox. Orders you approve are
  logged in `data/orders.log`.
- **Calls to you**: the message text and your number go to Twilio (if set up) or your Telegram @username to
  CallMeBot, a free outside service (not Telegram itself), so it can ring you and read it out. ntfy alerts go to
  ntfy.sh, a free public server: anyone who knows your topic name can read them, and it keeps them about 12 hours.
  Keep private details out of call messages.
- **Marketing and leads**: the brand profile (`data/marketing.json`) and leads (`data/crm.json`) stay on the laptop.
  When you ask for writing, your request and the brand profile go to the AI; a follow-up draft also sends that lead's
  notes. Nothing is sent to leads by JARVIS.
- **Websites**: your description (and the current page, when you change it) goes to the AI that writes it. Sites stay
  in Documents\JARVIS Sites until you say "publish"; then that site (and its photos) becomes public on GitHub Pages.
- **Holo desk**: served only to this laptop (127.0.0.1) and only to windows JARVIS opens (each request needs a
  random key kept in `data/desk.json`; web pages can't read it or send JARVIS commands). What it shows stays in
  memory and is never cached; it fetches nothing new except the weather, your calendar (the same lookups the
  morning briefing makes) and the market prices for its Markets panel, and only while it's open.
- **Data analysis** sends the column names, types and first five rows to the AI to write the calculation, which runs
  on the laptop; the results go back to the AI to explain. **Background research** and **deep think** send the
  question (and web pages it reads) to the AI models; deep think asks up to three providers at once.
- **JARVIS Cloud** (only if you set it up) runs in your own Google account: it keeps your Telegram bot token, your
  chat ID, your Gemini key, your city and your deadline list there, reads your Google Drive and Calendar (read-only)
  to answer you, and sends your Telegram messages to Gemini. Nobody else's chat is answered.
 The archive (`data/conversations.jsonl`, kept for good unless `JARVIS_HISTORY_DAYS` is set) never stores
exchanges that read or sent messages, email or the calendar, nor anything said by a voice that isn't yours. "Forget
our conversations" deletes it and the day summaries; `JARVIS_CONVERSATION_ARCHIVE=off` stops it.
- **Memory keeper, JARVIS Setup and the task observer**: the memory keeper sends archived exchanges (up to 40 at a
  time, with your saved facts) to the same free AI models that answer you, to pick out facts and write day summaries.
  JARVIS Setup sends a usage profile (your most repeated requests, tool counts, what's set up) when you ask for
  recommendations. The task observer's notes stay on the laptop (words from message, email or calendar requests are
  never kept) and go to the AI only when you ask for a review. Headroom runs entirely on the laptop. The Telegram bot answers only the chat you paired.

## Speed
Everyday commands ("open Chrome", "volume 30", "next song", "what time is it") skip the AI entirely: see Talk to it.
JARVIS starts recognising your command about half a second after you stop talking (it waits a little longer
if you stopped mid-sentence, e.g. after "open ..."), keeps the voice connection open while it thinks, and starts
speaking as soon as the first audio arrives instead of waiting for the whole sentence.
- When a question needs several lookups (weather and calendar and news, or a few web searches), they run at the
  same time instead of one after another.
- `JARVIS_THINKING=minimal` (default) keeps Gemini's thinking short; use `low`/`medium` for harder questions, or
  just say "think carefully" for deep think.
- Talking over JARVIS: it learns how loud its own voice comes back into the mic. If it stops itself while
  speaking, raise `JARVIS_BARGE_OVER` (e.g. 2.5) or `JARVIS_BARGE_MIN` (e.g. 900); if it doesn't stop when you talk
  over it, lower them (e.g. 1.6 / 400). `JARVIS_BARGE_LEVEL` is the stricter fallback for the Windows voice.
  Headphones make talking over it most reliable.

## If it doesn't hear you
1. Run the guided voice check (JARVIS pauses its wake word meanwhile):
   `.venv\Scripts\python.exe voice_check.py`. It shows your mic level, the wake-word score and what speech
   recognition heard, and saves recordings to `data/voice_check/`.
2. Wrong microphone? Set `JARVIS_MIC_INDEX` in `.env` (the check prints which one it used).
3. Wakes too rarely: lower `JARVIS_WAKE_SENSITIVITY` (e.g. 0.35). Wakes by itself: raise it.
4. Laptop mic-mute key (often F4 or F8 with a light) and Settings > Privacy > Microphone must allow desktop apps.

## Command line
```
pythonw jarvis.py                  open the window
pythonw jarvis.py --background     start hidden in the tray
pythonw jarvis.py --ask "open chrome"   send a command to the running JARVIS (handy for shortcuts)
pythonw jarvis.py --desk           open the holo desk (starts JARVIS in the tray if it isn't running)
python jarvis.py --quit            close the running JARVIS cleanly (to restart it: --quit, then start_jarvis.bat)
```

## Tests and history
The project is a local git repository (`.env`, `data/` and `site/` are never committed). Before and after any change, run
`.venv\Scripts\python.exe -m unittest discover -s tests -v` (about 20 s): it checks that every file compiles and
imports, runs ruff, and starts JARVIS in a silent self-test mode beside the running one. `git diff` shows what changed;
`git checkout -- file.py` undoes a change that hasn't been committed.

## Files
- `jarvis.py` — app: window, tray, floating orb, hotkey, wake word wiring, confirmations, startup
- `hud.py` — the golden holographic orb renderer
- `holodesk.py` + `holodesk.html` — the holo desk (its local server, telemetry, and the page itself)
- `brain.py` — the AI: system prompt, tool loop, multi-provider failover, the offline brain
- `messaging.py` — message notifications, WhatsApp and Phone Link (messages and calls)
- `models/jarvis-local.Modelfile` — the offline brain's settings for Ollama
- `tools.py` — everything it can do on the laptop; add new tools to `TOOLS` + `FUNCTIONS`
- `voiceid.py` — voice ID · `telegram_bot.py` — phone remote · `ocr.py` — reading the screen
- `mail_calendar.py` — email and calendar · `google_account.py` — Google sign-in · `focus.py` — focus mode · `watchers.py` — "tell me when…"
- `languages.py` — Tamil, Hindi and other languages · `presence.py` — auto-lock and welcome back
- `conversations.py` — the searchable conversation archive
- `recorder.py` + `audio_capture.py` — lecture/meeting recorder · `song_id.py` — "what song is this?"
- `study.py` — flashcards and spaced repetition · `camera.py` — the shared webcam and "look at this"
- `gestures.py` — gesture control · `interpreter.py` — live interpreter · `piper_voice.py` — offline voice
- `skills.py` + `skill_runner.py` — learnt skills (in `skills\`) · `imagegen.py` — pictures and wallpaper
- `wellbeing.py` — screen time, eye breaks, posture · `clipboard_history.py` · `deadlines.py` — deadline tracker
- `tools_extra.py` — the second batch of tools · `voice_fx.py` — the voice effect and HUD sounds · `briefing.py`
- `file_index.py` — file search by content · `scanner.py` — webcam scanner · `rewrite.py` · `tidy.py`
- `security.py` — intruder alert and find my laptop · `expenses.py`
- `market.py` — prices, watchlist, price alerts, holdings, paper trading · `broker.py` — real orders through Upstox
- `marketing.py` — content writer, brand profile, leads and follow-ups, market research · `sitebuilder.py` — websites
- `callme.py` — JARVIS calls your phone (Twilio phone call, Telegram via CallMeBot, or an ntfy alert)
- `phone.py` — controls your Android phone (Wireless debugging + mobile-mcp), its phone agent and quick controls
- `phone_app.py` + `phone_app.html` — JARVIS on your phone (the home-screen app and its server)
- `youtube_studio.py` — YouTube studio: research, original scripts, narration, stock footage, captions, thumbnail, private upload
- `yt_agent.py` + `youtube-agent-skill\` — the YouTube agent skill pack (hook scorer, title linter, coaching modes)
- `answering.py` — answering messages and calls for you, and calls JARVIS talks on
- `analysis.py` — data analysis and charts · `background.py` — background research jobs
- `cloud.py` + `cloud/Code.gs` — JARVIS Cloud (the laptop side and the Google Apps Script)
- `voice.py` — microphone, offline wake word, speech recognition, neural voice
- `routines.py` — reminders and recurring tasks · `monitor.py` — proactive alerts · `memory.py` — long-term memory
- `memory_keeper.py` — learns facts and day summaries from the conversation archive
- `squeeze.py` — Headroom: lossless packing of big tool results
- `setup_advisor.py` + `jarvis-setup-skill\` — JARVIS Setup, automation recommendations (adapted from Claude Code Setup)
- `task_observer.py` + `task-observer-skill\` — the task observer: where JARVIS fell short, and fixes to approve
- `empathy.py` — emotional intelligence: mood from your words, mood trend, check-ins after events, helpline
- `persona.py` — Ultron, the offline persona (voice in `voice_fx.py`, red orb in `hud.py`)
- `code_runner.py` — run_python: exact answers from a safe, calculation-only Python run
- `safety.py` — permission policy · `settings.py` — paths, settings, logging
- `data/` — your memory, routines, recent chat, settings, backups and `jarvis.log` (look here if something misbehaves)
