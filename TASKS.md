# Instructions for Claude: putting the day's posts into the autopost queue

The scheduled tasks for Sleeper Beat, Lore Beat and Ghost Beat (and Claude when building a story) do not ask the owner to
paste posts any more. They write one job file per post into this repo; GitHub Actions posts them on time, asks the owner
for hand-made images on Telegram, shows a preview and posts the comments. Follow this file exactly.

## 1. Get the repo

1. With the Claude_Code_Remote connector call `add_repo` with owner `pipe2weed-art`, repo `beat-autopost`, access `push`,
   and run the clone command it returns. Work inside that folder.
2. `git pull --rebase` before writing anything.
3. If you cannot clone or push, do not stop the task: finish the doc and the message as before, and put this line at the
   very top of the message: `⚠️ วันนี้ส่งเข้าคิวโพสต์อัตโนมัติไม่สำเร็จ ลงโพสต์เองตามข้อความด้านล่างนะครับ` (then the usual
   schedule reminder line stays).

## 2. One file per post

Path: `queue/<publish date YYYY-MM-DD>/<id>.json`. The id is `<publish date>-<page>-<kind>`, e.g.
`2026-11-29-lore-onthisday`. If a file with that id already exists, leave it alone (someone already queued it) and say so.
Never rename an id or move a job after it was pushed; to change a queued post, edit its file in place.

```json
{
  "version": 1,
  "id": "2026-11-29-lore-onthisday",
  "page": "lore",
  "post": true,
  "publish_at": "2026-11-29T15:00:00+07:00",
  "status": "ready",
  "title": "วันนี้ในอดีต: ยามาโตะออกรบครั้งสุดท้าย",
  "message": "<the post exactly as in its code block>",
  "image": {
    "mode": "photo_url | upload | none",
    "url": "<direct image file URL, photo_url only>",
    "prompt": "<English image prompt, upload only>",
    "tool": "chatgpt | gemini",
    "tool_note": "<short Thai note for the owner, optional>",
    "fit": "original | crop | pad",
    "card": {"template": "none | news | space | lore_cover | lore_news | ghost_news", "label": "", "lines": [], "highlight": [], "corner": "", "footer": ""}
  },
  "comments": [
    {"text": "<comment>", "link": "<fixed URL>", "link_to": ["<caption word>", "EP.1"], "fallback_text": "<comment without a link>"}
  ]
}
```

- `angle` (story jobs only: teaser, storyency, podcastpost, podcastclip, ep1clip, ep2clip): the story's style exactly as
  the "แนว:" line of its entry in คลังสารคดี, e.g. `"angle": "ไทย · สมคบคิด"`. The weekly report groups views by it, so
  every job of one story carries the same text. Changing it never re-posts anything.
- `page`: `sleeper`, `lore` or `ghost`. `title`: short Thai title for the owner (Telegram), not posted.
- `message`: copy the post text exactly as written in its code block (emoji, blank lines, hashtags, the 📚 list, the
  📷 credit line when a real photo is used). JSON-escape it (`\n` for new lines, `\"` never needed because posts use “ ”).
- `publish_at`: always with `+07:00`. Leave `status` as `ready`.
- Card fields (`label`, `lines`, `corner`, `footer`) are drawn by the system with a Thai font: plain Thai/English text only,
  **no emoji**, lines of at most ~20 Thai characters each (longer lines get smaller), `highlight` = 1-2 words from the lines
  to colour gold.
- `tool`: `chatgpt` normally; `gemini` when the picture shows a child (then `tool_note`: `มีเด็กในภาพ ใช้ Gemini`).
- `fit` for images the owner makes: `original` (never crop an infographic or a cover that has text in it).

### What each post type uses

| Page / post | time | image | card |
|---|---|---|---|
| Sleeper news (with a ✅ real image) | 12:00 | `photo_url` = the best ✅ image's direct file URL, `fit` `crop` | `news`: `label` = line 1 of the on-image headline (e.g. `ข่าวต่างประเทศ`), `lines` = lines 2-3, `highlight` = the key words, `corner` = `ภาพประกอบ` when the photo does not show the event itself, `footer` = `ภาพ: <credit>` |
| Sleeper news (no ✅ image) | 12:00 | `upload`, `prompt` = the AI image prompt **as written, Thai headline included** (the owner prefers ChatGPT's big on-image text to the bot's card), `fit` `original` | `none` |
| Sleeper space card (real agency image) | 12:00 | `photo_url`, `fit` `crop` | `space`: `label` = `ปริศนาอวกาศ`, `lines` = the on-image headline lines, `highlight` = key phrases, `footer` = `ภาพ: <credit>` |
| Sleeper space card (no real image) | 12:00 | `upload`, the AI card prompt **as written, Thai headline included**, `fit` `original` | `none` |
| Sleeper alien/UAP encyclopedia | 15:00 | `upload`, `prompt` = the infographic prompt as written | `none`, `fit` `original` |
| Lore วันนี้ในอดีต (usable real photo with a direct file URL) | 15:00 | `photo_url`, `fit` `crop` | `lore_cover`: `label` = `วันนี้ในอดีต`, `lines` = [short Thai title ≤ 20 chars, date line e.g. `7 เม.ย. 1945`], `highlight` = 1 key word of the title, `footer` = `ภาพ: <credit>` |
| Lore วันนี้ในอดีต (no real photo) | 15:00 | `upload`, `prompt` = the AI cover prompt **as written, Thai text included** (owner's choice, 4 Dec 2026: ChatGPT's big textured title looks better than the bot's card), `fit` `original` | `none` |
| Lore news | 12:00 | real photo → `photo_url` with the card; otherwise `upload` with the AI prompt as written and card `none` | `lore_cover`: `label` = `ข่าวประวัติศาสตร์`, `lines` = [headline ≤ 20 chars] |
| Lore แฟ้มอาวุธ / บุคคลสำคัญ | 18:00 | `upload`, infographic prompt as written | `none`, `fit` `original` |
| Lore สมบัติในประวัติศาสตร์ / Sleeper วัตถุปริศนา (real-photo album, from 10 Dec 2026) | 18:00 (Lore) / 15:00 (Sleeper) | `photo_url` = the first ✅ photo's direct file URL, `fit` `pad`, plus `"more": [the other ✅ direct file URLs, in the doc's order, up to 9]`; the post text ends with the photo credits line | `none` (real photos, no bot text on them) |
| Ghost ข้อห้ามยามค่ำ | T (20:30 until 30 Nov 2026, then 15:00) | `upload`, cover prompt as written (its Thai text stays) | `none`, `fit` `original` |
| Ghost ทำเนียบผี | 18:00 | `upload`, infographic prompt as written | `none`, `fit` `original` |
| Teaser / story encyclopedia / PODCAST post (story files) | as in the story's schedule | `upload` with the cover or infographic prompt from the story file | `none`, `fit` `original` |

Kinds for the id: `news`, `spacecard`, `spacecard2` (Sleeper second space card at 15:00, test 20 Dec 2026 - 2 Jan 2027), `ency` (Sleeper alien/UAP), `artifact` (Sleeper วัตถุปริศนา), `onthisday`, `weapon`,
`person`, `treasure` (Lore สมบัติในประวัติศาสตร์), `taboo`, `ghostfile`, `teaser`, `storyency`, `podcastpost`.

Real photos: news, space and วันนี้ในอดีต cards with a ✅ real photo are made by the bot (`photo_url` + its `news` /
`space` / `lore_cover` card), as before (owner's choice 12 Dec 2026, after trying owner-made cards for a day).
`ref_url` stays available but is not used for these. Album posts are posted by the bot with `photo_url` + `more`.

Album posts (`image.more`): every link must be a direct image file (jpg/png, not a web page) that the doc marks ✅
(public domain, CC0, CC BY or CC BY-SA). If a link is a page, a ⚠️ image or broken, leave it out; with fewer than 2
usable photos, still post with the ones there are.

### Full-bleed photo card "space_full" (owner's idea 22 Dec 2026, OK'd the same day)

Like the Bright TV / KornKT cards that drew many likes: the real photo fills the whole 4:5 frame, a full-width red
banner (card "label") and a big centred Thai headline ("lines", "highlight") over a dark fade at the bottom, the
credit ("footer") centred under it. The banner "ภาพจริง ไม่ใช่ AI" is ONLY for real telescope/agency photos, never for
an artist's impression or illustration (then use a plain label such as "ปริศนาอวกาศ" or none). Used for all Sleeper 12:00 cards (news and space) and the 15:00
spacecard2 from 23 Dec 2026. The 25 Dec card (Christmas Tree Cluster NGC 2264) was queued by hand; when a
<date>-sleeper-news or -sleeper-spacecard job already exists, the daily run skips the doc's 12:00 post.

### One-image encyclopedia card for all pages (owner's choice 20 Dec 2026)

The Sleeper one-image test (13-19 Dec) beat the infographics (alien encyclopedia avg 946 → 3,217 views, story
encyclopedia avg 879 → 12,513), and the owner chose in Telegram to keep it with no end date and try it on Lore and Ghost.
So the encyclopedia-type posts — Sleeper ency and storyency, Lore weapon, person and storyency, Ghost storyency (and
ทำเนียบผี/ghostfile when it returns after the 18:00 card test) — no longer use the infographic prompt. The job image is
ONE English prompt: a single photorealistic vertical 4:5 image in the page's own colour style (Sleeper deep navy +
teal-green + warm amber; Lore muted brown + desaturated steel-gray + warm amber; Ghost cold blue-green, deep shadows,
thin night mist, any spirit only as a vague half-hidden shape, no gore), the subject in the upper two thirds, then a
2-3 line Thai puzzle headline in the lower third (key phrase in amber, or pale ghostly green for Ghost) built from a
verified fact in the post or its 🔍 comment (a storyency never repeats the teaser's title or hook), a small 'ภาพจำลอง'
label, no other text, aspect_ratio: 4:5. Image "upload", fit "original", card "none", tool_note
"ภาพเดียว + พาดหัวไทยตัวใหญ่ (ทดลองแทนอินโฟกราฟิก) เช็กตัวสะกด". Album posts (treasure / artifact) and real-photo cards
stay as they are.

### Ghost stories are mini docs again (owner's choice 15 Dec 2026)

From the Ghost story with the 18 Dec 2026 teaser on, Ghost stories are queued exactly like Sleeper and Lore mini docs:
teaser, storyency, podcastclip, ep1clip, ep2clip and a fullclip on the page's next no-clip day 20:30 (Sleeper +3 days, Lore/Ghost +2), with the same comment links (EP.1 /
EP.2 / PODCAST) and real-photo comments under EP.2. Older PODCAST-only Ghost stories keep their old rules.

### Every post's comment carries a link (owner's choice 13 Dec 2026)

Every post gets at least one comment with a link. When the doc's comment has no 👇 line (taboo, วันนี้ในอดีต, a "no
matching story" encyclopedia comment, or a comment that names an old clip the bot cannot find by caption words), keep
it and add a second comment inviting readers to the page's latest PODCAST, ending with 👇, `link_to ["PODCAST"]`, plus
`fallback_text`. When the doc gives an official footage page ("🎥 คอมเมนต์คลิปต้นฉบับ" with a "🔗 ลิงก์…" line), add that
comment too with the official URL written on its own line after the 👇 (no link_to). Links are allowed in comments,
never in post text.

### Real photos as comments (owner's choice 12 Dec 2026)

Real photos are no longer inserted into the clips. A story entry's "ภาพจริง (คอมเมนต์ใต้ EP.2)" list (older entries:
"ภาพจริงแทรก") becomes extra comments on the EP.2 clip job, one comment per photo (2-3 photos, skip any marked as
possibly showing remains or violence, skip ones without a direct file URL): `{"text": "📸 ภาพจริง: <what it shows>\nภาพ:
<credit, no domains>", "on": <same words as the EP.2 job's first comment>, "photo": "<direct file URL>"}`. Facebook
fetches the file (attachment_url). Ghost PODCAST-only stories: on the PODCAST clip job instead.

Split between EP.2 and PODCAST (owner's choice 15 Dec 2026), for mini docs: with 2 or more photos, the LAST photo
goes on the PODCAST clip job instead (`"on"` = the PODCAST job's first comment words, e.g. `[<word>, "PODCAST"]`), the
rest stay on EP.2; with only 1 photo it stays on EP.2. So both clips carry a real photo with a short fact.

### A question for the owner (Telegram buttons)

A job with `"post": false`, `"comments": []` and `"ask": {"at": "<time +07:00>", "text": "<plain Thai question with the
numbers>", "choices": ["<answer 1>", "<answer 2>"]}` (2-4 short choices): the bot sends the question once at `ask.at`
with one button per choice. The answer is saved in `status/<id>.json` as `"answer"`; read it there (git pull) and act on it.

### Comments

Each comment from the message becomes one entry in `comments` (it is posted under the post once it is live):

- Plain comment, no link: `{"text": "<comment>"}`.
- Comment that ends with 👇 and invites readers to a story's clip: `{"text": "<comment>", "link_to": [<1-2 distinctive words
  that are surely in that story clip's Facebook caption, e.g. a key Thai word of the story title>, "EP.1"],
  "fallback_text": "<the same invitation without 👇 and without 'ที่นี่', e.g. ดูเรื่องเต็มได้ในคลิป EP.1 บนเพจ Lore Beat ครับ>"}`.
  The system finds that clip on the page and puts its link on a new line after the text; if it cannot find the clip
  within 90 minutes it posts `fallback_text` instead, and later edits that comment into the real one with the link once
  the clip shows up (within 48 hours).
- Two links in one comment (e.g. the comment under EP.2: back to EP.1, then on to the PODCAST): put `{link2}` where the
  first link goes and `{link}` (or nothing, = at the end) for the second, with `"link_to_2": [<story word>, "EP.1"]`
  next to `"link_to": [<story word>, "PODCAST"]`. Both links must be found, otherwise `fallback_text` is used.
- Story clip links (owner's choice, 5 Dec 2026) — every story comment that points to another clip carries its link:
  - under the story encyclopedia: two links, EP.1 (`{link2}`, `link_to_2` [word, "EP.1"]) then PODCAST (`{link}`),
    `after` = the EP.1 clip_at; PODCAST-only stories: the PODCAST link only.
  - under the PODCAST clip: link to EP.1 (`link_to` [word, "EP.1"], `after` = the EP.1 clip_at); PODCAST-only stories:
    link to the story encyclopedia post (`link_to` ["job:<storyency id>"]).
  - under EP.1: link to EP.2 (`link_to` [word, "EP.2/2"], `after` = the EP.2 clip_at; no `wait_for` needed).
  - under EP.2: EP.1 then PODCAST, as below.
  Each one's text ends with "… ได้ที่นี่ 👇" and has a `fallback_text` without 👇.
- A story made as PODCAST only, or "the latest PODCAST": `link_to` = [<a word of its title>, "PODCAST"] or just ["PODCAST"],
  with a `fallback_text`.
- Official footage comment (Sleeper): `{"text": "<comment ending with 👇>", "link": "<the official page URL>"}`.
- Clip cover: in each of those clip jobs (EP.1, EP.2, PODCAST) add `"thumb_from": "<the story's teaser job id>"` (see below).
  Once the clip is on the page the bot makes a 9:16 cover from the teaser image with a big label (EP.1 / EP.2 /
  PODCAST, taken from `clip_label`; override with `"thumb_label"`) and sets it on the clip, or sends it on
  Telegram when Facebook refuses.
- Clip covers are always made by the bot (owner's decision 11 Dec 2026): every EP.1, EP.2 and PODCAST clip job gets
  `thumb_from` the teaser (PODCAST: also `"thumb_label": "PODCAST"`) and NO `image`, even when the story entry has
  "Prompt ปกคลิป …" prompts (ignore those). The bot sends the finished cover with the clip reminder so the owner can
  pick it when uploading (Facebook does not show a bot-set cover on a landscape PODCAST video), then tries to set it.
- Full version ("ฉบับเต็ม", Sleeper and Lore mini docs, from 8 Dec 2026): one more clip job
  `<fullclip date>-<page>-fullclip`, `post: false`, `clip_at` 20:30 that day, where the fullclip date is a day with NO EP or PODCAST
  clip of that page (owner's choice 16 Dec 2026, so they don't split views): Sleeper = EP.2 date + 3 days (its teaser day), Lore and
  Ghost = EP.2 date + 2 days; `clip_label` "คลิปฉบับเต็ม",
  `caption` = the entry's "แคปชันฉบับเต็ม" (or, for older entries: the title + " | ฉบับเต็ม รวม 2 ตอน" — never write "EP.1"/"EP.2" in it, or the EP.1 link search could find it, the EP.1 caption's
  hook line, the hashtags), `thumb_from` the teaser with `"thumb_label": "ฉบับเต็ม"`, and one comment
  `on` [<clip word>, "ฉบับเต็ม"] = the entry's "คอมเมนต์ใต้ฉบับเต็ม" (or a short invitation to the PODCAST ending 👇)
  with `link_to` [<clip word>, "PODCAST"] and a `fallback_text`. The owner joins EP.1 and EP.2 in CapCut and posts it.
- Comments under a clip the owner posts by hand (story EP.1, EP.2, PODCAST): use a separate job with `"post": false` and
  `"on": [<words that will be in that clip's caption, e.g. the story title and "EP.2/2">]` on each comment; `publish_at` is
  not needed. The system waits until the clip is on the page (up to 48 hours).
  Give each of these clip jobs a reminder too: `"clip_at": "<when the owner should post the clip, +07:00>"`,
  `"clip_label": "คลิป EP.1"` (or `"คลิป EP.2"`, `"คลิป PODCAST"`) and `"caption": "<the clip's caption exactly as in
  the story file>"`. 30 minutes before clip_at the bot sends the owner the caption to copy, and reminds once more an
  hour after clip_at if the clip is still not on the page. The caption must contain the words in `on`.

Never put a link or a domain inside `message`. Links only go in comments.

Stories: once a `teaser`, `storyency`, `news`, `spacecard` Lore `onthisday` or Ghost `taboo` (owner's choice 15 Dec 2026) post is live, the system also posts its image as a Page
story by itself. Add `"story": false` to a job to stop that, or `"story": true` to add a story to another kind.

## 3. Check, then push

```
python3 -m autopost --check queue/<date>/
```

Every file must show ✓ or ! (warnings are fine only when you understand them). Fix every ✗ and check again. Then:

```
git add queue
git commit -m "งาน <page> <date>"
git pull --rebase && git push
```

If the push is rejected, `git pull --rebase` and push again (up to 3 times).

## 4. The message to the owner

Keep sending the task's usual message (it is the record and the manual fallback), with these changes:

- At the very top, before everything else:
  ```
  🤖 เข้าคิวโพสต์อัตโนมัติแล้ว ไม่ต้องลงเองครับ
  • <time> <short title> — <what the owner does: "รอบอทขอภาพใน Telegram (ChatGPT)" / "ใช้ภาพจริง ไม่ต้องทำภาพ" / "ไม่มีภาพ">
  ```
  one bullet per queued post, then a blank line.
- Replace the final "post X at HH:MM" schedule reminder line with: `📲 ระบบจะส่งข้อความขอภาพใน Telegram ทำภาพแล้วกดตอบกลับ (Reply) ข้อความนั้น ระบบจะตั้งเวลาโพสต์และคอมเมนต์ให้เอง`.
- Everything else (summaries, the code blocks, backups, the doc line) stays as the task prompt says.

## Ghost 18:00 real-photo card test (owner's choice 18 Dec 2026, 20 Dec 2026 - 2 Jan 2027)

On Ghost days that would carry a ทำเนียบผี (ghostfile) at 18:00, the doc has "### การ์ดภาพจริง:" instead: queue it as
kind `ghostcard` at 18:00, card template `ghost_news` (Sleeper news-card layout in Ghost's cold green; `label` = line 1 of
the doc's "พาดหัวบนภาพ", `lines` = lines 2-3, `highlight` = key words, `corner` `ภาพประกอบ` when the photo does not show
the place or object itself, `footer` `ภาพ: <credit>`), `photo_url` = the ✅ photo, `fit` `crop`; also a Page story.
Taboo at 15:00 unchanged. On 3 Jan 2027 the main chat compares `ghostcard` views with the earlier `ghostfile` posts and
asks the owner in Telegram.

## Lore 12:00 card test (owner's choice 18 Dec 2026, 20 Dec 2026 - 2 Jan 2027)

Every day (also the Lore clip day) a 12:00 Lore card with the Sleeper news-card layout in Lore colours: card template
`lore_news` (`label` = line 1 of the doc's "พาดหัวบนภาพ", e.g. `ข่าวประวัติศาสตร์`, `lines` = lines 2-3, `highlight` = the
key words, `corner` `ภาพประกอบ` when the photo does not show the event, `footer` `ภาพ: <credit>`), `photo_url` = the
✅ real photo, `fit` `crop`. Kind `news` when the doc section is "### ข่าว:" (fresh, fact-checked news), kind `histcard`
when it is "### การ์ดประวัติศาสตร์:" (real photo + one shocking verified fact). Both also go up as Page stories. Comments
as the doc gives them (a 👇 link to the matching story, `link_to` + `fallback_text`; otherwise the latest PODCAST). Never
a photo with a watermark or another company's credit on it. On 3 Jan 2027 the main chat compares their views with the
Lore 12:00 posts before 20 Dec and asks the owner in Telegram.

## Sleeper plan of 18 Dec 2026 (owner's choice)

- Test 20 Dec 2026 - 2 Jan 2027: on Sleeper no-clip days (D even) the 15:00 alien encyclopedia is replaced by a second
  space card, kind `spacecard2` (same fields as `spacecard`, `publish_at` 15:00, also posted as a Page story), from the
  doc's "### การ์ดปริศนาอวกาศ 15:00:" section. วัตถุปริศนา album days (kind `artifact`) stay. On 3 Jan 2027 the main
  chat compares `spacecard2` with the encyclopedias (`ency`) before the test (views and revenue) and asks the owner in
  Telegram (an ask job).
- Sleeper stories: impossible tech/ancient mysteries 7, space/doomsday 3, UAP/official files 3, science zombie 2 a month;
  each mini doc opens on the hidden/secret angle; fixed order to 4 Jan 2027 is in the rules doc.

## Story cycle from 17 Dec 2026 (owner's plan; wins over any older day formula, including the daily queue message)

6-day mini doc cycle: Sleeper, Lore, Sleeper, Ghost, Sleeper, rest (about 25 stories a month).
- Sleeper teaser days: unchanged (every other day; D from 13 Nov 2026 even).
- Lore teaser days: 20 Dec 2026, then every 6 days (L = days since 20 Dec 2026; L mod 6 = 0).
- Ghost teaser days: 22 Dec 2026, then every 6 days (G = days since 22 Dec 2026; G mod 6 = 0).
- Clip day = teaser day + 1 (storyency 15:00, PODCAST 18:00, EP.1 19:00, EP.2 19:30).
- Fullclip = a day with no EP or PODCAST clip of that page: Sleeper EP.2 + 3 days, Lore and Ghost EP.2 + 2 days.
Daily posts (from 20 Dec for Lore, 22 Dec for Ghost; before that the old 4-day pattern still runs):
- Lore: L mod 6 = 1 (clip day) → no daily posts; every other day → onthisday 15:00; and on L mod 6 = 2, 3, 4, 5 also the 18:00
  series post (weapon/treasure on 2 and 4, person on 3 and 5) — the Lore daily task writes whichever it made.
- Ghost: G mod 6 = 1 (clip day) → no daily posts; every other day → taboo at 15:00; on G mod 6 = 2, 3, 4, 5 also ghostfile 18:00.
Already queued jobs are not moved (e.g. Ghost teaser 18 Dec stays).

### A watch for a Claude check that may get stuck (owner's choice 22 Dec 2026)

A job with `"post": false`, `"comments": []` and `"watch": {"at": "<time +07:00>", "expect": "<id ending, e.g.
sleeper-ask-groups>", "text": "<plain Thai note>"}`: at `watch.at` the bot looks for a queue job whose id ends with
`-<expect>` and is dated on or after the watch job's own date. If there is none, it sends `text` once in Telegram (the
Claude check run probably waits for an approval in the main chat); if there is one, it stays quiet. Each check run that
queues an ask job also has a watch job the next morning 09:00; a check that postpones itself moves its watch job too.
Examples: queue/2027-01-31/2027-01-31-sleeper-watch-groups.json, queue/2027-02-04/2027-02-04-ghost-watch-round1.json,
queue/2027-02-08/2027-02-08-lore-watch-round1.json.

### PODCAST covers are landscape 16:9 (owner's choice 23 Dec 2026)

PODCAST clips are landscape, and Facebook's page grid shows them as a thin band, so the 9:16 cover's "PODCAST" label
was cut off. A clip job with `"thumb_label": "PODCAST"` now gets the `thumb_wide` cover (1920x1080): the story poster
on the right, a red bar, "PODCAST" big and the story title on the left, over a blurred copy of the poster. EP.1, EP.2
and ฉบับเต็ม keep the 9:16 `thumb` cover.

### Copy boxes in the bot's questions (owner's ask 23 Dec 2026)

In `ask.text` and `watch.text`, a part between ``` fences is sent as a Telegram <pre> block, which the Telegram
apps show with a copy button. Use it for any text the owner must paste somewhere else (a prompt for a new Claude chat,
a caption).

### Official UAP clip jobs: the ask carries everything (owner's feedback 23 Dec 2026)

When asking the owner to fetch an official UAP clip, the bot message must hold, ready to paste in one copy box: the
DVIDS page link of the exact clip, the resolution to pick (about 720p, under 30 MB), and the full prompt for the new
Claude chat WITH the clip's title, source office and official description already filled in (copied from the DVIDS
page), plus the line forbidding claims beyond that description. Never leave a "(paste here)" placeholder for the owner.

### Long-clip plan (owner's choice 24 Dec 2026)

- Monthly compilation clip (kind compilation, post false, clip_label "คลิปรวมเรื่อง"): 3-4 ฉบับเต็ม OF THE PREVIOUS MONTH
  (owner, 25 Dec 2026: never the early-2026 conspiracy-leaning stories), best performer first, joined by the owner in
  CapCut, 15-20 min, posted on the 1st at 21:00. First: queue/2027-01-01/2027-01-01-sleeper-compilation.json
  (December: เอเลี่ยนโบราณ, บาบา วานก้า, ระฆังออกซ์ฟอร์ด, เชื้อราซอมบี้). Pick next month's from the 1st-of-month CSV. LORE too from Jan 2027 (owner OK 1 Jan 2027): 4 best ฉบับเต็ม of last month, on the 3rd at 21:00 (first: 2027-01-03-lore-compilation, 300 สปาร์ตัน, อ่าวมะนาว, อินคา, ดีเดย์). Ghost: not yet (views too low) — revisit when Ghost clips grow.
- Repost of old top earners, 1-2 a month, after the main chat checks the old caption against today's rules.
- Weekly official UAP clip ask (Saturdays, see the daily queue run) and a monthly earnings-CSV ask (1st of the month).
- The bot's pin hint now also fires for comments carrying an official source link (DVIDS, NAVAIR, war.gov, AARO).

## Morning brief story names (owner, 25 Dec 2026)
The pinned brief names each clip by its short story name taken from the job title (e.g. "ฉบับเต็ม บ้านผีญี่ปุ่น"), never the caption's first line. UAP clips say "ตัดจากคลิปทางการ (DVIDS) ตามข้อความขอคลิปในแชทนี้", compilations "ต่อคลิปฉบับเต็มหลายเรื่องใน CapCut".

## Zoom on a point (owner, 25 Dec 2026)
- Owner side: a photo sent to the bot with a caption starting "ซูม" (e.g. "ซูม ล่างขวา", "ซูมกลาง 3 เท่า"; words บน ล่าง ซ้าย ขวา กลาง บนซ้าย บนขวา ล่างซ้าย ล่างขวา; default 2x) is cropped to a 4:5 window around that point before the card or crop. Image requests for card jobs carry this hint.
- Queue side: a job's image may carry "focus": {"x": 0-1, "y": 0-1, "zoom": 1-6} (x from the left, y from the top). Use it for real-photo cards whenever the subject is small in the frame and its place in the photo is known (e.g. the doc or the agency caption says where it is); leave it out when unsure. Big viral example: the Mars "jellyfish" card (24 Dec 2026, 167k views) only worked because the spot was cropped in.
- Re-crop after the fact (owner, 25 Dec 2026): replying to a 📅 preview (or an image request) with a text such as "ซูม ขวา", "ซูมบนซ้าย 3 เท่า" or "ไม่ซูม" makes the bot crop the same photo again and replace the scheduled post (st["zoom"], wins over the job's focus). The preview message tells the owner this. This is the safety net for automatic crops of real photos: Claude cannot see agency images from its workspace, so the owner checks the preview.
- "zoom" below 1 (down to 0.5) makes the window bigger than the photo and fills the rest with black: use it to lift a subject that would sit under the card's banner (e.g. 2026-12-30 bear card, zoom 0.8).
- Old photojournal.jpl.nasa.gov/jpeg/PIAxxxxx.jpg links now redirect to a web page, not the image: use https://assets.science.nasa.gov/content/dam/science/psd/photojournal/pia/pia<first 2 digits>/pia<id>/PIA<id>.jpg instead.
- The workspace can now download from NASA, ESA, Hubble/Webb CDNs, Wikimedia, ibiblio, Flickr and the Library of Congress (owner allowed them 25 Dec 2026): render real-photo cards locally with media.zoom + media.render_card and look at them before queuing.

## Sleeper 12:00 card rule (owner's choice 25 Dec 2026, from the 18-24 Dec stats)
The 12:00 card (and the 15:00 second space card) favours a REAL agency photo where something strange is clearly visible (Mars "jellyfish" 171,494 views vs 585-1,196 for generic space-fact cards). The Sleeper page task prompt has the full rule ("UPDATE 25 DEC 2026").

## Lore 12:00 card is permanent (owner's choice 25 Dec 2026)
The Lore 12:00 card (lore_news, news or history card) keeps running every day after 2 Jan 2027, no end date: this overrides the "20 Dec 2026 - 2 Jan 2027" window in the daily queue run text. Subjects favour real photos of warships, warplanes and war wrecks (HMS Hood 26,978 and Akutan Zero 14,170 views in 18-24 Dec). The treasure album (kind treasure) stays for now; owner wants to watch it longer (Phanom Rung album 104 views) — look at it again with the 1 Jan monthly CSV.

## Ghost 18:00 slot stopped; EP.1 to Sleeper's story (owner's choice 25 Dec 2026)
- From 26 Dec 2026 the Ghost 18:00 slot on ordinary days (G mod 6 = 2-5) tests NEW formats instead of the ghostcard / ทำเนียบผี (owner, 25 Dec 2026: keep posting, keep trying new content; the real-photo card got 112-163 views). G mod 6 = 2 and 5 → "### เรื่องสั้นตีสาม:" (kind ghostshort), 3 → "### หาให้เจอ:" (kind ghostspot), 4 → "### ถ้าเป็นคุณ:" (kind ghostwhatif). Each section has the post, an AI image prompt and a comment: queue it at 18:00 with the post text verbatim, image "upload" with the prompt as written, fit "original", card "none", the comment verbatim (a 👇 PODCAST invite gets link_to ["PODCAST"] + fallback_text; ghostspot's comment is the answer, posted as is). This overrides the daily queue run's Ghost 18:00 rule. Teaser days keep the 18:00 teaser, clip days keep the clips. Test runs to 8 Jan 2027, then compare views per format.
- For every Ghost story, also queue an ask job "<clip day>-ghost-ask-story" at 19:15 on the clip day (EP.1 goes up at 19:00): text "📲 แชร์ EP.1 <story title> ของ Ghost Beat ไปที่สตอรี่ของเพจ Sleeper Beat" with the steps (open the EP.1 post on Ghost Beat → แชร์ → แชร์ไปที่สตอรี่ → choose the page Sleeper Beat as the one sharing → แชร์ตอนนี้), choices ["แชร์แล้ว", "วันนี้ข้าม"]. Stories go to the Sleeper story only, never to Sleeper's feed.

## Date guards in --check (owner, 26 Dec 2026: "ต่อไปอย่าให้พลาด")
After a story teaser was shifted to the clip day by a date-replace bug, --check now fails (✗) when: a job's id date ≠ its publish_at/clip_at date; the file's date folder ≠ that date; an EP.1/EP.2/PODCAST clip job (thumb_from = the teaser) is not exactly one day after its teaser; or a post text holds a link or domain (e.g. "Space.com" in a source name — write "Space"). Never shift dates with blanket string replaces in builder scripts: set each job's time explicitly.

## Daily queue run — the steps (moved here 26 Dec 2026 so the scheduled message stays short and one file holds the rules)
The scheduled message only says "DAILY QUEUE RUN — follow TASKS.md". Owner's approvals behind it: 2 Dec (copy the page docs into the queue), 3 Dec (auto-made stories), 11 Dec (08:25), 17-25 Dec plan changes (sections above win). Keep credit use small; research only where a step says so. Reply in Thai. Text the owner must copy in a bot message goes inside ``` fences.
1. KEEP THE CHAIN ALIVE FIRST: list_triggers (include_completed false). There must be a "Daily autopost queue from docs" send_later (this chat) at 08:25 Asia/Bangkok for EACH of the next 7 days. Create only the missing ones with send_later, message exactly "DAILY QUEUE RUN — follow TASKS.md section \"Daily queue run — the steps\" in /home/claude/beat-autopost (git pull first). Resume anything missed since the last run.", initiation human_request. (Several days of buffer means one failed run, e.g. Claude out of usage, never breaks the chain.)
2. cd /home/claude/beat-autopost && git pull (missing folder: add_repo pipe2weed-art/beat-autopost push access, clone). CATCH-UP: look at the last day that has daily jobs queued; for every day from then up to today whose posts were never queued, queue only the posts whose time is still ahead (today's past slots move to ~45 min from now, say so); never post a past day. Story jobs from the library (step 5) are queued for every entry whose teaser date is today or later.
3. Due today (Bangkok date):
   - Sleeper (D = days since 13 Nov 2026): 12:00 news/spacecard from the doc every day, unless a "<today>-sleeper-news" or "-spacecard" job already exists (hand-queued Mars cards 27 Dec, 30 Dec, 2 Jan). D even: 15:00 ency / artifact album / spacecard2 (20 Dec-2 Jan) from the doc; a hand-queued Sleeper clip at 15:00 pushes it to 16:30.
   - Lore (L = days since 20 Dec 2026): 12:00 card EVERY day, no end date (news or histcard, lore_news). L mod 6 ≠ 1: 15:00 onthisday (lore_cover). L mod 6 = 2: 18:00 weapon; 4: 18:00 treasure album (or weapon); 3, 5: 18:00 person. L mod 6 = 1 = clip day: only the 12:00 card.
   - Ghost (G = days since 22 Dec 2026): G mod 6 = 1 clip day → nothing; else 15:00 taboo; G mod 6 = 2-5: 18:00 new-format post (from 26 Dec: ghostshort / ghostspot / ghostwhatif, see "Ghost 18:00 slot"); before 26 Dec the ghostcard.
4. Read each page's "## <d> <เดือนย่อ> <ปี>" section with mcp__Claude_Docs__export (markdown, file = tab id; Sleeper project ac474d85-3ff5-4049-a21e-a1a914e98e69 tab 94e159bc-ae10; Lore 5cda1ee1-62e4-48ff-b601-a1042544c399 tab c3cf9533-f48e; Ghost 45237aa4-7074-44bd-b286-ede09840afd5 tab c160fbf6-fab7). Parse with /home/claude/work/extract.py md_blocks() (or the bold label before each fenced block). No section for today → tell the owner which page is missing and send_later a re-check in ~60 min for that page.
5. New stories: library doc project 69a1ecc0-653f-4278-a018-34e6ec61c46f tab e02a0575-d388; queue every "## <teaser date> | <page> | <title>" entry with teaser date ≥ today and no "<date>-<page>-teaser" job: teaser D 18:00, storyency D+1 15:00, podcastclip D+1 18:00, ep1clip D+1 19:00, ep2clip D+1 19:30, fullclip 20:30 on D+1+3 (Sleeper) or D+1+2 (Lore/Ghost); Ghost stories also the 19:15 "-ghost-ask-story" job. SET EACH JOB'S DATE EXPLICITLY — never blanket string-replace dates (the 25 Dec bug); --check now fails on id/folder/teaser+1 mismatches.
6. Build jobs per the sections above ("What each post type uses", one-image card, full-bleed card, real photos as comments, every comment carries a link, zoom on a point). REAL-PHOTO CARDS: download the photo here (allowed hosts include NASA/ESA/Wikimedia/ibiblio/Flickr/LoC), render it with media.zoom + media.render_card, LOOK at it, and set image.focus so the subject is clearly visible above the banner; fix dead links (old photojournal.jpl.nasa.gov/jpeg links → assets.science.nasa.gov file links).
7. Weekly (Saturdays): official UAP clip ask + next-Thursday uapclip job (section "Long-clip plan"; prompt filled in, never placeholders). Monthly (1st): earnings-CSV ask at 10:00, and the compilation of last month's best ฉบับเต็ม on the 1st at 21:00 (pick from the CSV).
8. python3 -m autopost --check on every touched folder (fix every ✗), python3 tests/sim.py, commit, push (pull --rebase if rejected).
9. Report in Thai in the closing reply: "🤖 เข้าคิวโพสต์วันนี้แล้ว" + time / page / title list (mark ภาพเดียว / การ์ดเต็มกรอบ / ทดลอง…), any catch-up done, any failed scheduled task (list_triggers last_run FAILED), and that the bot asks on Telegram only for AI images.

## Recovery after a usage gap (owner, 26 Dec 2026)
If Claude ran out of usage: the bot keeps posting everything already queued (it runs on GitHub, not on Claude). At 10:00 it alerts in Telegram when a page has nothing queued today. When the owner types "ทำงานต่อ" in the main chat: do the "Daily queue run" steps now (step 1 restores the 08:25 chain, step 2 catches up), then check list_triggers for page tasks or the story maker that failed while out of usage and, for a missing story whose teaser is ≤ 2 days away, fire_trigger the story maker once.

## Owner-picked subject (26 Dec 2026)
- Never use the Rothschild family as a Lore subject (finance, not war; antisemitic conspiracy magnet).
- (จักรพรรดิฉงเจิน queued 29 Dec 2026; the doc's นโปเลียน person file of 29 Dec is unused — the Lore page task will offer it again.)

## Sleeper "ถ้า…" what-if card (owner's choice 27 Dec 2026, weekly test)
- Once a week on the Sleeper no-clip day (D even) that falls on Thursday or Friday (exactly one per week), the 15:00 slot is a "ถ้า…" card instead of the doc's 15:00 item (skip the doc's ency/spacecard2/artifact that day; the 12:00 card stays). First one: 2026-12-31-sleeper-whatif (Saturn at the Moon's distance), hand-made 27 Dec.
- The daily queue run makes it itself (the Sleeper page task does not): a space/science "what if" Thais share (planet at the Moon's distance, the Moon gone, Earth stops spinning, …), never the same subject twice; full daily-post fact-check, 2 sources per number; open on the consequence, not just the pretty view; one verified "เกร็ดที่คนส่วนใหญ่ไม่รู้" (a real-world case of it, like Dione); post rules as other Sleeper posts (no domains, refs by name, Sleeper hashtags incl. #ถ้าเกิดขึ้นจริง).
- Image: AI upload one-image prompt like the Saturn job (Thai headline in the lower third, small 'ถ้า…' line, 'ภาพจำลอง' label), never the real-photo card or its "ภาพจริงจาก NASA" label. id <date>-sleeper-whatif (kind whatif is in STORY_KINDS). Comment: 🔍 เกร็ดเพิ่มเติม + PODCAST invite 👇.
- Review with the weekly Sleeper CSV; drop it if it stays under the spacecard2/ency average.

## Ghost "เรื่องสั้นตีสาม" long-vs-short test (owner's choice 27 Dec 2026)
- Ghost A-format days (G mod 6 = 2 or 5) alternate short and long: 27 Dec short (done), 30 Dec LONG, 2 Jan short, 5 Jan LONG, 8 Jan short.
- On a LONG day the daily queue run rewrites the doc's "### เรื่องสั้นตีสาม" post itself before queuing: same idea, setting and final twist line, expanded to about 230-270 Thai words by adding 1-2 more scenes that build tension before the twist (sensory detail, short lines, no filler), keeping the first line hook, the 📜 fiction line, the question and the hashtags. Image prompt and comment stay as the doc gives them. Job title ends "(แบบยาว)"; short days end "(แบบสั้น)".
- Compare views, comments, shares and average reading of long vs short in the 9 Jan Ghost CSV check (trig_015nzK8294MRdur99rA2dZTb).

## Lore round-2 candidate (owner OK 28 Dec 2026)
- If the Feb 2027 Lore round-1 check moves Lore to round 2 (ancient/medieval battles), include a full mini doc on ไฟกรีก (Greek fire): the lost Byzantine secret formula, Arab sieges of Constantinople (670s / 717-718). It was already a 18:00 weapon file, so tell it as a story with a new angle. When updating the story maker's LORE TOPICS for round 2, put this in the list.

## Lore "รายละเอียดในภาพจริง" 12:00 card (owner's choice 28 Dec 2026, test)
- Every Wednesday and Saturday from 30 Dec 2026, the Lore 12:00 card is a detail card instead of the doc's ### การ์ดประวัติศาสตร์/ข่าว (skip the doc's card that day; if the doc has fresh war-history NEWS, keep the news and move the detail card to the next day). The daily queue run makes it itself (the Lore page task does not).
- Content: ONE real public-domain war photo (NARA, US Army/Navy/NHHC, LoC, Australian War Memorial items marked public domain / out of copyright, IWM items marked public domain, Commons files marked PD) — the original black-and-white, never a modern colorized version (colorists hold rights). Pick one everyday object soldiers used that is visible in it (boots, helmet, canteen, rations, dog tags, belt, watch…), with a "เอ๊ะ" fact verified by 2 sources and, when possible, a link to something Thais know today. No gore, dead bodies, swastikas or extremist symbols.
- Post 100-150 Thai words: first line with 1 emoji naming the object + the puzzle; hook question; what it is / why it was made that way / what remains today; 1 specific open question; 6-7 Lore hashtags incl. #LoreBeat #ประวัติศาสตร์สงคราม #รายละเอียดในภาพจริง; 📚 refs by name; "📷 ภาพ: <credit>". Comment: 🔍 เกร็ดเพิ่มเติม + PODCAST invite 👇 (link_to ["PODCAST"], fallback_text).
- Job: id <date>-lore-detailcard, 12:00, photo_url + fit crop + card lore_news (label "รายละเอียดในภาพจริง", 2 headline lines, highlight 1-2 words, footer "ภาพ: <credit>"), image.focus zoomed onto the object (render and LOOK before queuing). Never repeat an object or a photo used before.
- Seed ideas (check each first): รอยบากบนป้ายชื่อทหารอเมริกัน (the teeth myth vs the imprinting machine), เข็มขัดพันเข็ม senninbari ของทหารญี่ปุ่น, หมวกเหล็กทรงจานของทหารอังกฤษ (Brodie), ห่ออาหาร K-ration, นาฬิกาข้อมือที่เกิดจากสนามเพลาะ WWI. Skip จิกะทาบิ (another page just did it).
- Review in the weekly Lore CSV against the warship/warplane cards.

## Sleeper "ฟ้าคืนนี้" sky-event posts (owner's choice 28 Dec 2026)
- Only for big events that สดร. (NARIT) announces ahead (meteor showers, eclipses, supermoons, planet line-ups); never satellite/space-station pass times (need live orbit data, can be off by minutes).
- First one: ฝนดาวตกควอดรานติดส์. In the 2 Jan 2027 daily run, search for NARIT's 2027 announcement (WebSearch/WebFetch; at least 2 sources, NARIT + a Thai news outlet). If found, queue 2027-01-03-sleeper-skytonight at 09:00: first line with ✨ + the night and time, then time window, direction to look, peak rate, moon, where to watch (dark open place), as NARIT says; one easy open question (which province / where they will watch); Sleeper hashtags incl. #ฟ้าคืนนี้ #ฝนดาวตก; refs by name. Image: a NASA public-domain photo of a Quadrantid/meteor (download, render, look) with card space_full label "ภาพจริงจาก NASA ไม่ใช่ AI" and a headline with the night and time; if none, an AI upload prompt with 'ภาพจำลอง'. No NARIT photos (reuse not clear). If NARIT has not announced yet, check again in the 3 Jan run and post at 12:00 instead of skipping. DONE 2 Jan 20:00: 2027-01-03-sleeper-skytonight queued for 09:00 (NASA EO Christina Koch ISS photo; perihelion 09:33 Thai time, 147.1 million km). The 3 Jan run must not queue another.

## Lore treasure album 5 Jan 2027 = ดาบเหล็กดามัสกัส (owner OK 28 Dec 2026)
- The 5 Jan 2027 Lore 18:00 treasure album (L mod 6 = 4) is ดาบเหล็กดามัสกัส / wootz steel, made by the daily queue run itself (skip the doc's album that day; if the doc's album is a different subject, keep it for the next treasure day by leaving it unused).
- Photos: 3-5 museum open-access CC0 images of real wootz/Damascus blades (The Met Open Access, Art Institute of Chicago CC0, Smithsonian CC0, or Commons PD/CC BY): a full saber first, then a close-up of the watered pattern, then context. Never colorized or watermarked copies from other pages.
- Angle: the name says Damascus but the steel came from south India and Sri Lanka (wootz); the watered pattern; the 2006 Nature paper (Reibold et al., TU Dresden) on carbon-nanotube-like structures and the later doubts (Verhoeven); why the method was lost; most "Damascus" knives sold today are pattern-welded, a different technique. Full fact-check, 2 sources each (check the last-production date before using it).
- Another page posted this topic on 28 Dec 2026 (350 likes, 118 shares): tell it in our own words and order; do not copy their structure or lines.

## 2 Jan 2027 Sleeper 15:00 = repost of the missed 27 Dec album (owner OK 31 Dec 2026)
- 2027-01-02-sleeper-artifact (ทรงสิบสองหน้าแบบโรมัน, missed on 27 Dec because of Wikimedia HTTP 429) is queued by hand: skip the Sleeper doc's 15:00 item that day. After 15:10 check its status: tell the owner whether all 4 Wikimedia photos loaded (this is the first live test of the 429 fix).

## Sleeper 30-day review decisions (owner approved 31 Dec 2026)
Data 30 Nov-29 Dec: NASA real-photo cards = 22 posts but ~80% of 2.18M views (median ~138K since 24 Dec "shapes on Mars" cards); แฟ้มลับ / UFO-case / artifact posts at 15:00 median ~1.3K; teasers ~2.2K; EP clips ~2K; PODCAST best clip (~4.2K, ~3 min avg watch).
1. 15:00 on Sleeper NO-CLIP days (D even), from 4 Jan 2027 for one week (4, 6, 8, 10 Jan): post a second NASA real-photo space card instead of the doc's แฟ้มลับ/UFO/artifact item. Exceptions: the weekly "ถ้า…" what-if card keeps its 15:00 slot; fixed one-offs already queued stay. Prefer "looks like something familiar" shapes (Mars/Moon pareidolia, odd terrain) — real NASA/JPL/ESA public-domain photos only, render and look before queueing, card space_full, label "ภาพจริงจาก NASA ไม่ใช่ AI". Never repeat a photo already used. After 11 Jan compare 15:00 views vs the old median (~1.3K) and ask the owner in the Telegram bot whether to keep it.
2. Card comments: when the card's subject matches an existing Sleeper clip/PODCAST (Mars, Moon, signals, Area 51 …), point the comment to that PODCAST by name instead of the generic "PODCAST ล่าสุด" line: link_to ["PODCAST", "<a word in that PODCAST caption, e.g. its short title>"] (resolve() matches clip captions containing all the words); fallback text names the story, with no link. Check the word really appears in that caption.
3. New Sleeper library stories: lean to space / Mars / signals-from-space / NASA-anomaly topics (what the audience now follows); keep UAP stories but fewer pure folklore-mystery ones.

## Lore 30-day review decisions (owner approved 31 Dec 2026)
Data 30 Nov-29 Dec: 12:00 real-photo cards ~60% of 420K views (median ~24K); naval topics = 6 of top 8 (USS Arizona oil 127K, Yamato file 58K at 15:00, Scharnhorst onthisday 16K); non-naval 15:00/18:00 posts median ~450; EP ~1K, PODCAST ~600.
1. Sea first: when choosing the 12:00 card, weapon file, detail card or onthisday event, prefer warships / submarines / naval battles when a good option exists (from the doc's alternatives or the day's other events). Not every day — at most ~4 of 7 days naval, so the page doesn't feel one-note.
2. Next Lore library stories: suggest naval topics first (Yamato, Bismarck, USS Indianapolis, …) when the owner/story maker picks the next Lore documentary.
3. Real photo at 15:00: for onthisday (and weapon/person files when it fits), use a real public-domain photo of the event (NHHC/ibiblio, IWM non-commercial excluded, US gov, Library of Congress, Wikimedia PD) instead of the AI cover when one exists: card lore_news or lore_cover, render and look first, never colorized, footer credit. If no usable photo, keep the AI cover with 'ภาพจำลอง'.
After 14 Jan 2027 compare naval vs non-naval and real-photo vs AI 15:00 views and report in the Telegram bot.

## Ghost 30-day review decisions (owner approved 31 Dec 2026)
Data 30 Nov-29 Dec: only 15.5K views in 61 posts, flat ~2-5K/week; nothing above 2.7K; best = PODCAST (median ~450, Okiku 2.6K), short story 481, taboo median ~190, encyclopedia ~140, EP ~170. Likely cause: AI-only images, no real-photo card that Facebook pushes to non-followers.
1. NEW daily Ghost 12:00 card "ภาพผีจากภาพโบราณ" — one-week test 1-7 Jan 2027 (job id <date>-ghost-ghostcard — existing kind, already in STORY_KINDS and the report; template lore_news-style card or space_full, label "ภาพจริงจากภาพพิมพ์โบราณ ไม่ใช่ AI" — for a woodblock print say "ภาพพิมพ์ญี่ปุ่นโบราณ ไม่ใช่ AI").
   - Source: public-domain/CC0 museum images only — The Met Open Access (images.metmuseum.org + collectionapi.metmuseum.org allowed since 31 Dec; image files redirect to images2.metmuseum.org, which needs allowing too before the workspace can look at them — until then the bot (GitHub) still downloads them and the owner checks the 📅 preview; search with curl "https://collectionapi.metmuseum.org/public/collection/v1.1/search?q=<words>&hasImages=true&limit=20" (old v1/search is retired), then /public/collection/v1/objects/<id> → use only isPublicDomain=true and its primaryImage URL), Library of Congress (loc.gov item pages), or Wikimedia PD files (expect 429 → bot retries). Never images marked copyrighted, never photos of living people, no gore.
   - Subjects: Japanese yūrei/yōkai prints first (Hokusai Hyaku monogatari: Okiku/Sara-yashiki, Oiwa lantern, Kohada Koheiji, Shūnen, Warai-hannya; Kuniyoshi, Yoshitoshi "New Forms of 36 Ghosts", Toriyama Sekien yokai books), then other Asian. One subject per day, never repeat.
   - Post: name the ghost at once + one vivid detail (Ghost encyclopedia rule), 1-2 verified facts (artist, year, the story behind it), open question, page hashtags, no references (Ghost rule), comment opens "🔍 เกร็ดเพิ่มเติม…" + link_to PODCAST (prefer a matching PODCAST e.g. ["PODCAST","โอคิคุ"]).
   - Museum print scans carry a paper margin: trim it first (crop the image file to the printed area, then upload the trimmed copy is not possible — so use focus with zoom ≥1.15 to push the margin out of frame), and set focus so the whole ghost stays inside (day-1 Oiwa card cut the top of the lantern face and showed grey side margins).
   - Always download, render and LOOK before queueing (crop to the ghost, keep the print uncolored/unaltered, footer "ภาพ: <museum> (สาธารณสมบัติ)").
   - After 8 Jan compare with Ghost's old medians (~150-450) and ask the owner in the Telegram bot whether to keep it.
2. Japanese/Asian ghosts first for the next Ghost library stories, PODCAST picks and encyclopedia files (Okiku and the Japanese haunted-house story were the page's best); Thai ghosts continue too.
3. Keep the short-vs-long เรื่องสั้นตีสาม test as planned (compare on 9 Jan, ask in the bot).

## Sleeper idea on hold: "ขยะอวกาศที่ตกให้คนเห็น" round-up (owner OK 31 Dec 2026)
Post after the 15:00 NASA-card test ends (after 11 Jan 2027), on a free Sleeper 15:00, OR sooner as the hook if a NEW fireball/reentry makes news (2 sources). Content: 1 Dec 2026 fireball near Bagdarin, Buryatia ~07:00 local — Russian Academy of Sciences team: likely LandSpace Zhuque-2E 2nd stage (Newsweek Japan; China not confirmed); 16 Dec 2026 flash at Cape Chelyuskin, possible Long March 3B stage reentry, link unconfirmed (New Space Economy); + our 29 Dec Chiang Mai contrail post. Re-check facts before writing. AI image with 'ภาพจำลอง' (never reuse other people's clips). Hedge: "น่าจะเป็น", "ยังไม่ยืนยัน".

## One-off: 5 Jan 2027 Sleeper 12:00 (owner OK 1 Jan 2027)
2027-01-05-sleeper-spacecard is already queued by hand (White Sands footprints, USGS real photo, checked and cropped). The 5 Jan daily run skips the doc's Sleeper 12:00 card that day, and the Ghost 12:00 ghostcard is also done by hand (Apophis curse papyrus, Met 28.3.113, checked) — do not make another. Idea for later: more "real photo + ancient mystery" cards from US-gov public-domain sources (USGS/NPS) fit Sleeper's ปริศนาโบราณ group.

## One-off: 6 Jan 2027 Lore 12:00 detail card (owner OK 1 Jan 2027)
2027-01-06-lore-detailcard is queued by hand (Mōko Shūrai Ekotoba bomb + Takashima wrecks incl. Nov 2026 third wreck, links to PODCAST ลมกามิกาเซ่ 1281). The 6 Jan daily run skips the doc's Lore 12:00 card. Image: first URL (Mooko-Suenaga.jpg) was only 500x254 px → blurry, badly cropped preview; switched on 1 Jan to 'Mōko Shūrai Ekotoba 2.jpg' (3184x1461, same scene) with focus x0.62 y0.47 zoom0.62 (checked on the small copy: bomb + archer + Suenaga on the horse). Not viewed in hi-res (workspace 429): in the 6 Jan run try once to download and look. LESSON: check a Wikimedia file's pixel size before queueing (≥1500 px on the short side of the crop).

## Looking at Wikimedia (or any 429/blocked-but-public) images before queueing
The workspace gets HTTP 429 from upload.wikimedia.org. Owner approved (1 Jan 2027) the fetch-images workflow: add the image link(s) to fetch/request.txt, commit, push → GitHub downloads them (autopost/fetchimg.py, same retry as the bot) into fetch/out/<sha1-12>.jpg (max 2400 px) and fetch/out/index.txt ("name WxH link", W x H = ORIGINAL size, or "name ERROR why link"). Wait ~1-2 min, git pull, then render with media.render_card(template, media.zoom(data, focus), card) and look. Reject files whose original short side is too small for the crop (<~1000 px). Public-domain/CC images only (the repo is public). Old lines in request.txt can stay; fetched links are skipped.

## Met photo links: ALWAYS the original file
Lesson 1 Jan 2027: the vase story's photo comments used images.metmuseum.org/CRDImages/.../web-additional/... (tiny ~100-200 px) → pixelated comments on the page. Always take primaryImage from collectionapi.metmuseum.org/public/collection/v1/objects/<id> (path /original/), check isPublicDomain, download it and look before queueing. The photo comment has no re-post, so a bad one must be fixed by hand on Facebook.

## Monthly compilation clip cover (from 2 Jan 2027)
Every <date>-<page>-compilation job gets a bot-made cover: "thumb_from" = the teaser job of the month's best story (its image is the background), "thumb_label" = "รวม 4 ปริศนา" (Sleeper) / "รวม 4 ศึกจริง" (Lore), "thumb_title" = "ปริศนาเดือน<เดือน>" / "ศึกจริงเดือน<เดือน>". thumb_title (new field) overrides the cover's title line, which otherwise is the thumb_from job's title.

## 4 Jan 2027 Sleeper 15:00
2027-01-04-sleeper-spacecard2 already queued on 2 Jan (Mars "flower" PIA25077, checked) — the first day of the 15:00 NASA-card test. The 4 Jan run does not make another 15:00 Sleeper post.

## Story encyclopedia vs teaser (owner approved 2 Jan 2027, test)
Teaser = the story (hook, characters, stops at the cliffhanger, AI poster). storyency = the evidence file: (1) no fact/number/quote that the teaser already used, (2) a REAL public-domain photo of the object/place/person when one exists (museum/NASA/US-gov; look and crop first; card template of the page), else the one-image AI prompt, (3) ends with "🎬 คลิป “<short title>” EP.1 ขึ้นคืนนี้ 19:00 ที่เพจ <page> ครับ" (it posts on clip day; this one line is the exception to "no time promise"), (3b) its image subject differs from the teaser poster's main object (e.g. teaser = person with a radio → storyency = the place/base or a real photo, never the same radio again); check both prompts before queueing, (4) its hashtag set differs from the teaser's (keep the page tag first, swap the rest for evidence words). When queueing a library story, check this and rewrite the storyency message if needed. Compare storyency views vs the old median (Sleeper แฟ้มลับ ~1.3K) after ~5 stories and report in the bot.

## Lore treasure album 11 Jan 2027 = Hippos (Sussita) gold hoard (owner OK 2 Jan 2027)
Made by the 11 Jan queue run (skip the doc's album that day), 12:00-slot rules for albums as usual (AI images with 'ภาพจำลอง' — the Univ. of Haifa photos are copyrighted). Facts checked 2 Jan (Times of Israel, Live Science, Ynet, JPost, Israel National News): 97 pure gold coins + dozens of gold earring fragments with pearls/semi-precious stones/glass; found end of July 2025 by volunteer metal detectorist Edie Lipsman, announced by Dr. Michael Eisenberg (University of Haifa) Sept 2025; likely hidden before the Sasanian-Persian conquest of 614 CE, never recovered even after the Byzantines returned ~15 years later; traces of the cloth pouch on some coins; a rare coin minted in Cyprus in 610, only the 2nd found in Israel; coins with portraits of Phocas and Heraclius. Angle: a family hid its life savings in a wall gap fleeing the Persian army... nobody came back for 1,400 years. Say only "near the Sea of Galilee"; do NOT mention Golan Heights or which communities sided with the invaders. Comment question: if you had to flee a war tonight with one bag, what would you take.

## One-off: 7 Jan 2027 Ghost 18:00 = creepypasta test (owner OK 2 Jan 2027)
2027-01-07-ghost-ghostnet (new kind, in STORY_KINDS) is queued by hand: "ตำนานอินเทอร์เน็ต: เดอะแบ็กรูมส์" (origin-story format, facts checked: 4chan /x/ thread 12 May 2019; photo traced May 2024 via archived 2003 page to the 2nd floor of a former furniture store in Oshkosh, Wisconsin being turned into a HobbyTown RC raceway; A24 film by Kane Parsons released May 2026, the studio's highest-grossing). The 7 Jan run skips the doc's 18:00 ghostwhatif that day. Creepypasta rules: tell WHERE the legend came from (checkable facts), never retell an authored story in full; original AI images only (no owned characters); skip legends tied to real harm to children (Slender Man, Momo, Blue Whale). Next candidates if it does well: Polybius (ตู้เกมที่ทำให้คนเล่นฝันร้าย), Lavender Town (เพลงเกมที่ว่ากันว่าทำให้เด็กป่วย). Compare its views with Ghost 18:00 formats in the 9 Jan check.

## 12 Jan 2027 Sleeper 15:00 = อุกกาบาตฟู่คัง album (owner OK 2 Jan 2027)
2027-01-12-sleeper-artifact is queued by hand with status HOLD: skip the Sleeper doc's 15:00 item that day. Facts checked (2 sources each): found 2000 near Fukang, Xinjiang, ~1,003 kg; pallasite, <1% of meteorites; olivine clusters up to 11 cm; ~4.5 billion years; studied at Univ. of Arizona, cut in half, half sold as slices; Bonhams New York April 2008, main mass ~420 kg, expected >$2M, unsold. Left out the other page's unsourced numbers (70 ล้านบาท, 0.3%, 81 ก้อน, 525,000 ปอนด์, tridymite). The lunch story stays as "ว่ากันว่า" (Reuters via a mailing-list copy).
First photo carries the space_full card "ภาพจริง ไม่ใช่ AI" (owner: that label gets many likes; keep it on real-photo posts). Photos (seen via fetch-images, all sharp): NHM Vienna backlit slice (Wolfgang Sauber), ASU slice (Daderot), main mass (Nicholas Silvestri), backlit close-up (James St. John, Flickr). NOT used: Fukang 005/006 (look like auction-house photos, one has a Heritage Auctions mark).
DONE 3 Jan: licences confirmed via the Commons API lookup in fetch-images (NHM CC BY-SA 3.0, Daderot CC0, Silvestri CC BY-SA 4.0, St. John CC BY 2.0); credits added, status ready.

## STANDING RULE (owner, 3 Jan 2027): what works on one page gets tried on the other pages
Whenever a test wins on one page (views, likes, shares), adapt the same technique for the other two pages (fit it to each page's genre and tone rules) and say so in the test report. Keep a short list here:
- Real-photo card with the red "ภาพจริง ไม่ใช่ AI" label (Sleeper NASA cards, ~80% of Sleeper views; Lore 12:00 cards ~60%) → Ghost: real haunted-object albums (below). Every real-photo post on any page carries the label on the first image.
- Sleeper 15:00 second card test (4-10 Jan) → if it wins, try a Lore 15:00 real-photo slot next (already partly: Lore "real photo at 15:00" decision).
- Monthly compilation clip (Sleeper, Lore) → Ghost once it has 4 finished stories in one month.
- Specific PODCAST link in comments (Sleeper) → Lore and Ghost comments too.

## Ghost 12:00 "ของจริงที่ว่ากันว่ามีผีสิง" (owner OK 3 Jan 2027)
Plan: after the ghostcard test ends (7 Jan), Ghost 12:00 alternates between "ภาพผีจากภาพโบราณ" (ghostcard) and real haunted-object albums (kind ghostobject, 3-4 real photos, label card "ภาพจริง ไม่ใช่ AI" on photo 1, template ghost_news or lore_cover style crop check). First one: 9 Jan 12:00 = กระดาน Ouija (create it in the 7 or 8 Jan queue run; the 8 Jan ghostcard report still goes out).
Rules: Ghost tone ("คนเชื่อว่า…", never ask whether it is real); the object's facts (year, maker, where it is now, owner) need 2 sources; folklore line only if characters are invented; no references (Ghost rule). Photos must be free to reuse: PD (Met API isPublicDomain, US government works such as US patent drawings) or a confirmed CC licence (credit the author + licence). The workspace cannot open Commons file pages, so a Commons licence must be confirmed some other way (the Commons-API lookup in fetch-images was blocked by the safety check on 2 Jan; the owner may allow it), otherwise use PD-by-law images only. NEVER: the Annabelle film doll (studio IP), press/agency photos of the real Annabelle, the Dybbuk box (known eBay invention). Met has no Ouija board (checked 3 Jan). Queue candidates: Ouija (1890s patent drawing = PD as a US patent), Robert the Doll (Key West), Busby's Stoop Chair (Thirsk Museum); Thai/Asian objects first whenever a free photo exists.

## Commons licence lookup (owner OK 3 Jan 2027)
To confirm a Commons licence, add a line to fetch/request.txt:
https://commons.wikimedia.org/w/api.php?action=query&format=json&prop=imageinfo&iiprop=url|size|extmetadata&iiextmetadatafilter=LicenseShortName|Artist&titles=File:<name>|File:<name2>  (URL-encoded)
push, wait ~90 s, git pull, read fetch/out/<sha>.txt (index line says TEXT). Credit = author + licence on every CC photo.
