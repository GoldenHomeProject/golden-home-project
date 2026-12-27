## WEEKLY REVIEW — 2026-12-27

**Data limits:** `ceo_review.py:57` cuts the data at 15,000 characters, so the prompt held only engagement logs, ending partway through Dec 26. I added context from the repo. I have no click or revenue figures; the latest affiliate note shows **0 of the 3 Associates sales** needed by about Mar 18.

**Week (Dec 19–26):** views 34,070 → 34,900 (+830, about 119/day, against about 194/day last week). Videos 319 → 332. Subscribers showed 6,660 throughout. Christmas may explain some of the slowdown.

### What worked (by views; no $ signal exists)
YouTube permalinks aren't in the data.

| Video | Peak views | Likes | Comments |
|---|---|---|---|
| Stop heating the whole house for one cold room | 251 | 3 | 1 |
| Stanley Quencher tumbler in Peony | 183 | 0 | 1 |
| Stop blaming your hair for the frizz | 103 | 1 | 1 |

- The backyard-games Short (388) led early in the week but is last week's winner.
- "Stop…" problem hooks still look stronger than most "Why…" hooks, though video ages differ. The Stanley result shows a known brand name can compete too.
- The 1 comment per video is probably our own pinned shop link.

### What didn't work
- **Instagram:** every post in the latest insights pull has 0 likes and 0 comments, including [the controller carousel](https://www.instagram.com/p/DhRg6TtlJzj/) and [the light-up disc](https://www.instagram.com/p/DhUHoCCHusV/).
- **Roundup:** "8 Amazon Finds (Dec 20)" reached 1 view.
- **Newer "Why…" Shorts:** bath mat (20) and dumbbells (6) were weak, though they may still be young.

### Flywheel health
- **Trend Scout:** working. Today's top five cover closet, pantry, couch, hallway and bathroom. However, its hooks invent first-person experience ("I fixed my overstuffed closet for $38"), a trust and FTC risk if published.
- **Content Engine:** **its output is going unused.** 15 queue items await video, and the Reel Producer schedule was retired on Dec 22. I didn't score the scripts against AIDA or Grand Slam.
- **Reel publishing:** working through the newer motion pipeline. Both Dec 26 reels have YouTube, Instagram and Facebook IDs.
- **Blog Writer:** 7 new dated posts, Dec 21–27. Indexing status in Search Console is unknown.
- **Repurposer:** 1→20 is unverified. I found no recent run in the agent log. The weekly YouTube job did make 8 Shorts from one roundup.
- **Measurement:** Instagram reach and saves fail with a permission error (#10). The daily motion reels also don't appear in the insights file.

### Next week priorities (by expected ROI)
1. **Affiliate tracking (owner + Affiliate Optimizer):** pull Associates clicks and orders by tracking ID into the repo. Without this, nothing can be ranked by money.
2. **Content Engine:** pause it, or feed its hooks into the motion pipeline. Also ban invented first-person claims in the Trend Scout prompt.
3. **CEO Review:** summarize each source before building the prompt, instead of cutting raw JSON. Last week's review asked for the feed to be fixed.
4. **Instagram Insights:** fix the token's permissions and include the motion reels.
5. **Motion pipeline:** shift from gift hooks to New Year resets (closet, pantry, ornament storage), using "Stop…" openers.

**Owner items, outside the content plan**
- **Security, do first:** a Google alert dated Dec 25 says saved passwords for the shared Gmail account were found in a breach. Run Password Checkup and change them.
- **CJ AliExpress:** the agent log says the dormancy window expires **Dec 30**. Decide whether it's worth keeping.

### Hypothesis to test
**Bet:** for New Year organizing products, "Stop [problem]" openers will get at least 1.5× the median views of "Why…" openers.

**Measure:** publish 6 of each, alternating time slots, and compare median YouTube views at 72 hours. Record video IDs so each result can be traced. This sample shows direction only, and says nothing about sales.

I haven't changed any files. I can make the truncation fix in `ceo_review.py` if you like.