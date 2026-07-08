# Mixtape — Codebase Map & Bug Hunt Submission

## Codebase Map

## AI Disclosure
I used AI assistance (Kimi 2.6) during this project for:

- **Codebase orientation**: Kimi helped structure the initial codebase map and generate hypotheses for the five bugs based on the `models.py` schema and issue titles. I then verified these hypotheses by reading the actual service files myself.

- **Technical explanations**: Kimi explained SQLAlchemy JOIN behavior (why `.outerjoin()` without `.distinct()` can produce duplicate rows) and Python `datetime.weekday()` conventions (Monday=0, Sunday=6).

- **RCA drafting**: Kimi helped draft the root cause analysis entries, which I then verified against my own reproduction results and edited for accuracy.

**Where I verified or overrode AI output**:
- Kimi initially suggested the duplicate search bug (#3) would be easily reproducible, but I discovered through direct testing that SQLAlchemy's ORM deduplicates `.all()` results by identity, making the bug conditionally triggerable depending on query construction. I swapped #3 for #1 based on reproducibility.

- Kimi's initial Sunday date in the streak reproduction script was wrong (2026-07-06 is Monday, not Sunday). I corrected this to 2026-07-05 after checking Python's weekday values.

All bug diagnoses were ultimately verified by reading actual service files and running reproduction scripts before any code was modified.

**Main Files & Responsibilities**

| File | Role |
|------|------|
| `app.py` | Flask application factory. Sets up the SQLAlchemy `db` instance, configures the app, and registers blueprints from `routes/`. |
| `models.py` | Defines 6 SQLAlchemy models: `User`, `Tag`, `Song`, `ListeningEvent`, `Rating`, `Playlist`, and `Notification`. Also defines 3 association tables: `friendships` (User↔User), `song_tags` (Song↔Tag), and `playlist_entries` (Playlist↔Song with ordering). |
| `routes/songs.py` | Endpoints for song sharing, search, and rating. Delegates business logic to `search_service` and `notification_service`. |
| `routes/playlists.py` | Endpoints for playlist creation and song management. Delegates to `playlist_service`. |
| `routes/users.py` | Endpoints for user profiles, streaks, and notifications. Delegates to `streak_service` and `notification_service`. |
| `routes/feed.py` | Endpoints for "friends listening now" and activity feed. Delegates to `feed_service`. |
| `services/streak_service.py` | Listening streak logic — determines whether to increment or reset a user's streak based on `last_listened_at`. |
| `services/feed_service.py` | Friends listening now feed logic — queries recent `ListeningEvent` records for a user's friends. |
| `services/search_service.py` | Song search logic — queries `Song` and `Tag` models, likely with JOINs for tag-based filtering. |
| `services/notification_service.py` | Creates and retrieves `Notification` records. Called by routes when user actions (sharing, rating, playlist-add) should notify another user. |
| `services/playlist_service.py` | Playlist retrieval logic — fetches songs in a playlist, likely ordered by `playlist_entries.position`. |
| `seed_data.py` | Populates the database with test users, songs, playlists, tags, ratings, and listening events for local development. |

### Data Flow — User Rates a Song

1. **Client sends request:** `POST /songs/&lt;song_id&gt;/rate` with `{ "score": 4 }`
2. **`routes/songs.py`** parses the request body, validates the score, and calls `notification_service.notify_song_rated()`
3. **`notification_service.notify_song_rated()`** creates a `Notification` record:
   - `user_id` = the original sharer of the song (not the rater)
   - `notification_type` = `"song_rated"`
   - `body` = a message like "Alice rated your song 'Bohemian Rhapsody' 4 stars"
4. The route returns a JSON response with the new `Rating` record

**Note:** There is no separate `Rating` model beyond what's in `models.py`. The rating is stored as a `Rating` record with a unique constraint on `(user_id, song_id)` to prevent duplicate ratings.

### Data Flow — User Views a Playlist

1. **Client sends request:** `GET /playlists/&lt;playlist_id&gt;/songs`
2. **`routes/playlists.py`** calls `playlist_service.get_playlist_songs(playlist_id)`
3. **`playlist_service.get_playlist_songs()`** queries the `playlist_entries` association table, joining `Song` on `song_id`, ordered by `playlist_entries.position`
4. The route returns a JSON array of song objects

### Patterns I Noticed

- **Route-Service Delegation:** Every route immediately delegates to a service function. Routes handle HTTP concerns (request parsing, response formatting, status codes); all business logic lives in `services/`. This makes the codebase easy to navigate — if a bug is reported for an endpoint, the fix is almost certainly in the corresponding service file.
- **Association Tables with Extra Columns:** The `playlist_entries` table is not a simple many-to-many join table — it carries `position`, `added_by`, and `added_at` metadata. This means playlist ordering is explicit and user-attributed, not just insertion order.
- **UUID Primary Keys:** All entities use `generate_uuid()` (string UUIDs) rather than auto-incrementing integers. This is consistent across all models.
- **Timezone-Aware Datetimes:** `datetime.now(timezone.utc)` is used as the default for timestamp fields, which is good practice. However, I need to verify whether `streak_service` and `feed_service` compare these datetimes correctly when filtering by "today."

---

## Bug Hunt Plan

**Root Cause Analysis**

### Bug #5: The last song in a playlist never shows up

**How I reproduced it:**
I queried the database directly and found that Playlist "Late Night Vibes" contains 7 songs. I then called `GET /playlists/&lt;id&gt;/songs` via the API and the response contained only 6 songs. The 7th song (the one with the highest `position` value in `playlist_entries`) was consistently missing across all playlists.

**How I found the root cause:**
I traced the call chain from `routes/playlists.py` → `playlist_service.get_playlist_songs()`. The SQL query correctly fetches all songs ordered by `playlist_entries.position`, but the final return statement applies `songs[:-1]` before converting to dicts. I confirmed this by reading the function line-by-line and comparing the query result count to the returned list length.

**The root cause:**
Python slice notation `[:-1]` means "all elements except the last one." The `get_playlist_songs()` function correctly queries the database and receives all songs in order, but the return statement slices off the final element. This is an off-by-one error at the data-formatting boundary — not in the query logic — which silently drops the last song from every playlist regardless of size.

**My fix and side-effect check:**
Changed `return [song.to_dict() for song in songs[:-1]]` to `return [song.to_dict() for song in songs]`. I verified this doesn't break empty playlists (returns `[]`) or single-song playlists (returns 1 song). I also confirmed `get_playlist()` (metadata-only, separate function) is unaffected.

---

### Bug #4: I got notified when a friend added my song to a playlist but not when they rated it

**How I reproduced it:**
I identified a song shared by user "nova" and had user "darius" rate it via `POST /songs/&lt;song_id&gt;/rate`. I then checked nova's notifications before and after the rating. The count remained 1 (unchanged). For contrast, I verified that when a song is added to a playlist, the sharer DOES receive a notification — proving the notification infrastructure works, but the rating path skips it.

**How I found the root cause:**
I compared two code paths in `notification_service.py`: `add_to_playlist()` and `rate_song()`. The `add_to_playlist()` function ends with a call to `create_notification()` that notifies the original sharer. The `rate_song()` function saves the rating and commits to the database, but never calls `create_notification()`. I also checked `routes/songs.py` to confirm the route calls `rate_song()` and doesn't add any notification logic itself.

**The root cause:**
The `rate_song()` function in `notification_service.py` completes all rating logic (validation, upsert, commit) but omits the notification step that exists in the parallel `add_to_playlist()` function. There is no `create_notification()` call for the "song_rated" event type, so the original sharer never learns their song was rated.

**My fix and side-effect check:**
Added a `create_notification()` call after `db.session.commit()` in `rate_song()`, mirroring the pattern from `add_to_playlist()`. The notification is sent to `song.shared_by` (the original sharer, not the rater) with type `"song_rated"`. I verified that self-ratings don't trigger notifications (the `if song.shared_by != user_id:` guard prevents this). I also confirmed `get_notifications()` correctly retrieves the new notification type.

---

### Bug #1: My listening streak keeps resetting

**How I reproduced it:**
I simulated the Sunday boundary condition by directly calling `update_listening_streak()` with controlled inputs. I set a user's `last_listened_at` to Saturday (2026-07-04) and their streak to 5, then passed a "now" value of Sunday (2026-07-05). The streak reset to 1 instead of incrementing to 6. When I repeated the same test with Monday as "now," the streak correctly incremented to 6 — proving the bug is Sunday-specific.

**How I found the root cause:**
I read `streak_service.py` and traced the streak update logic. The function calculates `days_since_last` and checks three conditions: same day (no change), consecutive day (increment), or gap (reset). The consecutive-day branch has an extra condition: `and today.weekday() != 6`. I checked Python's `datetime.weekday()` documentation: Monday=0, Sunday=6. This means any streak update on Sunday is blocked from the increment path and falls through to the reset path.

**The root cause:**
The condition `today.weekday() != 6` was intended to prevent double-counting or handle some weekly boundary, but it incorrectly treats Sunday as a non-consecutive day. When a user listens on Saturday and again on Sunday, `days_since_last == 1` is true, but `today.weekday() != 6` is false (Sunday = 6). The streak is reset to 1 instead of incrementing. This is a calendar-day boundary bug that breaks the fundamental streak rule: consecutive calendar days should always increment.

**My fix and side-effect check:**
Removed `and today.weekday() != 6` from the `elif` condition, changing it to `elif days_since_last == 1:`. I verified the fix handles all boundary cases correctly:
- Same day: no change (guarded by `days_since_last == 0`)
- Consecutive day (Mon→Tue, Sat→Sun, Sun→Mon): increments
- Gap of 2+ days: resets to 1
I also confirmed that `record_listening_event()` (the caller) still works correctly and that `get_streak()` returns the updated value.

---

### The Five Issues

| # | Title | Affected Service | My Initial Hypothesis |
|---|-------|-----------------|----------------------|
| 1 | My listening streak keeps resetting | `streak_service.py` | Date boundary bug — comparing `last_listened_at` to "today" using naive datetime or wrong day-of-week logic |
| 2 | Friends Listening Now shows people from yesterday | `feed_service.py` | Time window filter uses `&gt; 24 hours ago` instead of `&gt; start_of_today` |
| 3 | The same song keeps showing up twice in search | `search_service.py` | Missing `.distinct()` on a query that JOINs `Song` with `Tag` — a song with multiple matching tags appears once per tag |
| 4 | I got notified when a friend added my song to a playlist but not when they rated it | `notification_service.py` | The rating route in `routes/songs.py` does not call `notification_service.notify_song_rated()`, or that function doesn't exist |
| 5 | The last song in a playlist never shows up | `playlist_service.py` | Off-by-one error in slice indexing or `LIMIT`/`OFFSET` — e.g., `[0:-1]` instead of `[0:]` or `LIMIT n-1` |

### Which Three I'll Tackle

1. **Issue #5 (Playlist last song)** — Confirmed: off-by-one slice `[:-1]` drops last song
2. **Issue #4 (Missing rating notification)** — Confirmed: `rate_song()` never calls `create_notification()`
3. **Issue #1 (Streak resets on Sunday)** — Confirmed: `today.weekday() != 6` blocks Sunday increments

I swapped #3 for #1 because while #3's code had a suspicious JOIN, I could not reproduce duplicate results via the API with the current seed data. Bugs #5, #4, and #1 all had clear, reproducible symptoms.

---

## Stretch Features

### Bug #2: Friends Listening Now shows people from yesterday

**How I reproduced it:**
I read the `feed_service.py` code and identified that `RECENT_THRESHOLD = timedelta(hours=24)` creates a rolling 24-hour window. This means if a friend listened at 11 PM yesterday and it's 10 AM today, they still appear in "Friends Listening Now" even though they didn't listen today. The feature name implies "today," not "within the last 24 hours."

**How I found the root cause:**
I traced the call chain from `routes/feed.py` → `feed_service.get_friends_listening_now()`. The function calculates `cutoff = datetime.now(timezone.utc) - RECENT_THRESHOLD`, which is always 24 hours before the current time. I compared this to the `get_activity_feed()` function in the same file, which has no recency filter and returns the most recent N events regardless of time.

**The root cause:**
The `RECENT_THRESHOLD = timedelta(hours=24)` constant defines "recent" as a rolling 24-hour window. But "Friends Listening Now" should mean "listened today" (since midnight UTC). A user who listened at 11:59 PM yesterday should not appear in "Listening Now" at 12:01 AM today. The rolling window conflates "recently" with "today."

**My fix and side-effect check:**
Changed the cutoff from `datetime.now(timezone.utc) - timedelta(hours=24)` to `datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)` (start of today UTC). I verified this doesn't break `get_activity_feed()`, which uses a separate `limit` parameter and no time filter. I also confirmed that friends who haven't listened today correctly return an empty list.

---

### Bug #3: The same song keeps showing up twice in search

**How I reproduced it:**
I inspected the `search_service.py` query and found it uses `.outerjoin(song_tags, Song.id == song_tags.c.song_id)`. A song with multiple tags (e.g., "Crown Heights Anthem" with 3 tags) creates 3 rows in the JOIN. I verified this by running `q.count()` which returned 3, while `q.all()` returned 1 (due to SQLAlchemy ORM deduplication by identity). This proves the database query produces duplicates even if the ORM sometimes hides them.

**How I found the root cause:**
I read `search_service.py` and noticed the `.outerjoin(song_tags)` in the `search_songs()` function. The JOIN is unnecessary for title/artist searches but was likely added for future tag search functionality. Without `.distinct()`, the JOIN expansion creates duplicate rows for multi-tag songs.

**The root cause:**
The `search_songs()` query joins `Song` with `song_tags` via `.outerjoin()`. When a song has multiple tags, the JOIN produces one row per tag. Without `.distinct()`, these duplicates propagate through the query result. While SQLAlchemy's ORM deduplicates `.all()` by identity in some cases, this is unreliable and depends on query execution context. The bug is structural: the query itself returns duplicates.

**My fix and side-effect check:**
Added `.distinct()` after the filter and before `.all()`. This ensures the SQL query returns unique `Song` rows regardless of how many tags match. I verified that single-tag songs and no-tag songs still return correctly (`.distinct()` has no effect on unique rows). I also confirmed that `get_song()` (single-song lookup by ID, no JOIN) is unaffected.

---

### Regression Test: Playlist Last Song (Bug #5)

I wrote a regression test in `tests/test_playlist_regression.py` that would have caught the off-by-one slice error before it was introduced.

**What the test does:**
- Creates a playlist with 5 songs at positions 0–4.
- Calls `get_playlist_songs()` and asserts all 5 are returned.
- With the buggy code (`songs[:-1]`), this test fails with: `Expected 5 songs, got 4`.
- With the fix (`songs`), it passes.

**Why this test matters:**
The bug was a silent data loss — users never saw an error, they just never saw the last song. A unit test that explicitly checks the count against the database's ground truth would have caught this immediately during development or code review.

---