# NDR Rescue

A chat assistant for failed deliveries. When a courier cannot deliver a cash-on-delivery order, NDR Rescue messages the customer, sorts out a new delivery in their language, records the result in the courier's system, and shows the operations desk every conversation with a button to take over.

NDR stands for non-delivery report: the record a courier raises when a delivery attempt fails.

## Try it

Live site: https://ndr-rescue-agent.indiasouthcentral.cloudapp.azure.com

- **Sign in:** press "Continue with the demo account". There is nothing to type.
- **The data is made up.** Every delivery on the live site is a practice shipment from the courier's sandbox TMS, with a made-up customer. No real order or person is in it.
- **The customer's side:** open any chat in the console and follow "Open customer view".

The scope of the pilot, the client's targets and the gaps in the client's own numbers are in the [discovery note](docs/discovery.md).

The design, the data model and the trade-offs are in [ARCHITECTURE.md](ARCHITECTURE.md).

## Feature status

Working means built, covered by tests and running on the live site.

| Feature | Status | Notes |
|---|---|---|
| Discovery note | Done | [docs/discovery.md](docs/discovery.md) |
| TMS client: retries with backoff, rate limit, paging, idempotent writes | Working | `app/tms.py`, `app/limiter.py`, `app/outbox.py` |
| New failed deliveries picked up from the TMS | Working, by polling | For named pilot brands. Off on the live site, where no brand is named. The TMS webhook is not used |
| Conversation in English, Hinglish, Hindi script and Tamil script, with an opener for each failure reason | Working | Each reply is in the language the customer last wrote in |
| Outcomes: new delivery slot, corrected address with landmark and pincode check, switch to prepaid, confirmed return | Working | Each is read back and written only after a yes |
| One reminder when there is no reply | Working | After 30 minutes, then a flag for the desk |
| Polite close on refusal or abuse | Working | |
| Language model for messages the word rules cannot read | Working | On the live site since 26 Dec, with `claude-haiku-5-5`. It answers in a fixed shape and the reply is still fixed text. Without `MODEL_API_KEY`, or when a call fails, the word rules decide alone |
| Write-back to the TMS, never twice | Working | Saved first, then sent again until the TMS answers clearly |
| Timeline of every event for a delivery | Working | On each chat's page in the console |
| Operations console: list with filters, conversation view, takeover | Working | |
| Console numbers: contacted, resolved, rescued, time to resolve | Working | Cost per rescued shipment is not shown yet |
| Personal data masked in model prompts and logs | Working | `app/mask.py` |
| No promise of a refund or a discount | Working | Every reply is fixed text |
| STOP opts the customer out | Working | Written to the TMS at once. Every chat about that shipment goes silent, not only the one it was said in |
| Pincode serviceability check | Working | Asked of the TMS before an address is read back |
| Accuracy check on the sample conversations | Not built | |
| Settings per brand: tone, allowed actions, languages | Not built | Only the list of pilot brands |
| Voice call to a customer who does not reply | Not built | |

## How it works

The conversation works end to end. The assistant reads and answers in English, Hinglish (Hindi typed in Roman letters), Hindi script and Tamil script, for each thing a customer can ask for:

| The customer | The assistant | Written to the TMS |
|---|---|---|
| asks for a new delivery day and time | reads it back and waits for a yes | `reattempt` |
| sends a corrected address | checks the pincode with the courier, reads the address back and waits for a yes | `address` |
| sends an address and a day and time | reads both back once and waits for a yes | `address`, then `reattempt` |
| wants to pay online | reads it back and waits for a yes | `payment-mode` |
| did not order it, or does not want it | reads the return back, with no persuading, and waits for a yes | `rto`, with the reason |
| says STOP | confirms once and never messages again | `opt-out`, at once |
| asks for something else after the outcome is written | says what stands and that the team will be in touch, and flags the chat for the desk | nothing |
| keeps writing after the outcome is written | says what stands once. If the customer writes again, says once that the team will be in touch, flags the chat for the desk and then leaves it to a person. A thank-you gets no second answer | nothing |
| asks for money off, is angry, or is off topic | answers in one line | nothing |

Nothing is written before the customer says yes, except an opt-out. A Sunday, a day more than three days ahead, or a time of day that is already over is never booked: the assistant says why and offers the nearest day and time that can be booked. A pincode that is not six digits is refused and never repaired, and one the courier does not deliver to is asked for again. A second message the assistant cannot understand flags the chat for the operations desk.

Each message goes through three small stages: `app/reader.py` works out what it means, `app/policy.py` is a table that picks the next step from that meaning and the state of the chat, and `app/conversation.py` takes the step.

Reading a message starts with word rules (`app/understand.py`). If the message has a fixed shape, such as STOP, a yes or a no, an address, one day with one time of day, or a pincode, that read is final. Anything else goes to a language model (`app/model.py`), which answers in a fixed JSON shape with four fields: what the customer wants, a day word, a time of day and a reason for refusing. The model has no tools and writes no reply. It cannot give a date, a pincode or an address, because the shape has no place to put one. Code works out every date and makes every TMS call, and nothing the model says is written before the customer's yes.

Before a message leaves the app, `app/mask.py` swaps the customer's name, every address the chat has held, phone numbers, emails and any run of four or more digits for placeholders. A message that reads like an address is never sent at all. Log lines go through the same mask.

If the model is slow, fails, answers outside the shape, or has used up its calls for the day, the word rules' read stands. If they cannot read the message either, the customer gets a short help reply and the chat is flagged for the desk at once. Each decision is saved with who read it (rule, model or degraded), and each model call with its time, tokens and cost. With no `MODEL_API_KEY` set, the app runs on the word rules alone. Every write to the TMS is saved in a database first and sent again until the TMS gives a clear answer, so a change is never lost and never made twice. Chats and a full history of what happened are saved in the same database, so a restart in the middle of a chat loses nothing.

Every reply is fixed text from `app/replies.py`, written once in each of the four languages, with code filling in the date, time of day, address or pincode. A chat opens in the language recorded on the order. If the order has none, it opens in the usual language of the order's city, and failing that in English. The opening message fits the reason the delivery failed: an order that failed on its address is asked for the address, and one that failed because the cash was not ready is offered online payment. After that, each reply is in the language the customer last wrote in. `app/language.py` reads it from the script and the words of the message. A message that shows no language, such as STOP or a pincode, leaves the chat in the language it was in.

The two eval endpoints keep a written contract, spelled out as tests in `tests/test_contract.py`. One request has one time budget, 50 seconds by default, however many TMS calls it makes. When it runs out, a write that is not confirmed yet stays in the outbox, the reply says "we will confirm" and never "booked", and the background loop finishes the write and then saves the confirmation in the chat. Every failure has a planned status:

| Status | When |
|---|---|
| 200 | It worked. Also when something broke while acting on a message: the customer gets a holding reply that promises nothing, and the chat is flagged for the desk. |
| 401 | The TMS will not take the API key. |
| 404 | No such failed delivery, or no such conversation. |
| 422 | The body is not the JSON asked for. |
| 503 | The TMS gave no answer in time, or something broke before anything was done. The same call can be sent again. |

An order that comes without a name, a brand or an item still gets a clean opener. A message longer than 4,000 characters is not read: only its start is kept, and the customer gets the short help reply. An error is logged through the mask and never shown to the caller.

A customer who does not reply gets one reminder. A timer inside the app runs every 30 seconds. A chat that has waited 30 minutes for the customer (`REMINDER_AFTER_MINUTES`) gets a short message that says we are still waiting, repeats the question the chat is waiting on, and ends with the way to stop. A chat gets one reminder and never a second. If there is still no reply 30 minutes later (`FLAG_AFTER_REMINDER_MINUTES`), the chat is flagged for the operations desk. It stays open, so a later message is handled as usual. No reminder goes to a chat that has closed or opted out, that is already flagged for the desk, or that is waiting on the TMS and not on the customer. Nothing is written to the TMS for a customer who never replies.

The same timer keeps the "we will confirm" promise. Once the TMS has answered, it closes the chat and saves the confirmation. If the TMS said no, or never answered in two days, it says so and flags the chat for the desk. A reminder or a late confirmation is never returned by the eval endpoints. It is saved in the chat's history.

The timer also covers a stop in the middle. A customer's yes is saved, with the exact changes it covers, before anything is sent to the TMS. If the app is stopped after that and before the customer was answered, the timer carries on from that yes when the app starts again: it finishes those changes and no others, and tells the customer the result. A message that was cut off before it was read is never taken for a yes. The customer is not asked to say yes a second time.

The operations console is the front page. It needs a sign-in. There is one desk account, set with `CONSOLE_EMAIL` and `CONSOLE_PASSWORD`, and with no password set nobody can sign in. Signing in puts a random token in a cookie that scripts cannot read and other sites cannot send. The database keeps only a hash of the token. A session ends after 12 hours, and signing out ends it at once. On a demo site (`DEMO_SIGN_IN=1`) the sign-in page also has a button that signs in as the desk account with nothing typed.

The console shows the failed deliveries of one TMS account: the one whose key is in `TMS_API_KEY`. A chat started with any other key is not shown and cannot be touched from it. The list has the most recently active chat first, a status filter (open, flagged, taken over, resolved, opted out) and a reason filter, and it refreshes itself every ten seconds. Above the list are four numbers, read from the event history:

| Number | What it counts |
|---|---|
| Contacted | Failed deliveries we wrote to the customer about. |
| Resolved | Of those, the ones where the TMS has confirmed everything the customer said yes to. A new address whose re-attempt was refused, is still waiting for its answer, or was never sent is not resolved. An opt-out is not an outcome. |
| Rescued | The share of the contacted deliveries with a confirmed outcome that is not a return to the seller. |
| Time to resolve | From our first message to the TMS confirming. The middle value of all resolved deliveries. |

A chat's page shows the conversation and the timeline of the delivery: every message, every decision with who read it (rule, model or degraded), every model call, and every TMS write with its result.

The desk can take a chat over with one button. From then on the assistant is silent in that chat. It answers no message, asks no model and sends no reminder, and the person at the desk writes to the customer from the page. Two things still happen, because the customer is owed them whoever has the chat: a STOP is obeyed, and a booking the customer had already said yes to is finished and confirmed. Nobody can write to a customer who has said STOP. Handing the chat back drops whatever was read back before the takeover, so a later yes cannot book it.

The customer's side of a chat is a page of its own, at `/chat/` followed by the chat's id. It shows what the customer would have on their phone: their own messages and everything sent to them, in order, with the time of each in Indian time. That includes the reminder, a confirmation that came late and anything the desk wrote. A message from the desk looks like any other message from Dellivery, and nothing of the console is on the page: no flags, no timeline and no name of anyone at the desk. A message typed there goes through the same three stages as any other, so every rule above holds on the page too. The page asks for news every four seconds and shows a new message without a reload.

The page has no sign-in. A chat's id is 32 random characters, and whoever has the link has that one chat and no other. So the page is off unless `CUSTOMER_CHAT_ENABLED=1`, and while it is off its address does not exist. A link that leads to no chat gets one plain page, the same for every wrong id. A customer who has said STOP can still read the chat, but the box to write in is gone. If a message cannot be taken, the page says it was not sent and gives the words back. No browser or proxy may keep a copy of the page, no search engine may list it, and no other site is told its address. With the page on, each chat in the console has an "Open customer view" link.

New failed deliveries are picked up without anyone asking. The courier's TMS keeps the list of failed deliveries, and the same timer reads it for the courier's own account (`TMS_API_KEY`): one page of 50 on each run, the next page on the next run, and from the first page again after the last. A delivery on the page gets a chat if its brand is in the pilot (`PILOT_BRANDS`), it has no chat yet for this failed attempt, and the customer has not said STOP on that shipment. The chat is opened by the same code the eval endpoint calls, so the first message, its language and the reminder are the same whoever opened it. Every failed attempt has its own id in the TMS, so a shipment that fails a second time gets a chat for that attempt, unless the customer has said STOP. With no brand named in `PILOT_BRANDS`, or with no `TMS_API_KEY`, the list is never read.

Reading the list stays out of the way of customers. It may use only 15 of the 25 TMS calls a minute the app allows itself on a key, so a customer's message never waits behind it. One read may take 10 seconds at most, tries included, so a slow TMS does not hold up the reminders. If the TMS gives no answer in that time, the same page is read again on the next run. A record that cannot be read is skipped, and the rest of the page still get their chats. Log lines about the list carry no key and nothing about a customer.

Not built yet: a list in the console of the failed deliveries outside the pilot, which are read but not written to.

## Run it locally

Needs Python 3.12.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8080
```

Then open http://localhost:8080. The health check is at http://localhost:8080/healthz.

To sign in to the console, start the app with `CONSOLE_PASSWORD` set, and with `TMS_API_KEY` set to the key of the TMS account whose chats it should show. The email is `desk@dellivery.example` unless `CONSOLE_EMAIL` says otherwise.

To see a chat as the customer does, start the app with `CUSTOMER_CHAT_ENABLED=1` as well, open the chat in the console and follow "Open customer view".

## Run the tests

```bash
pytest
```

## Settings

Set these as environment variables. `.env.example` lists them.

| Variable | What it does |
|---|---|
| `TMS_BASE_URL` | Base URL of the courier's TMS API. Defaults to the practice sandbox. |
| `EVAL_HOOKS_ENABLED` | Set to `1` to switch on the eval endpoints under `/api/eval`. |
| `TMS_CALL_BUDGET_SECONDS` | How long one TMS call may keep trying before giving up. Defaults to 45. |
| `REQUEST_BUDGET_SECONDS` | How long one request to the eval endpoints may take in all, however many TMS calls it makes. Defaults to 50. |
| `REMINDER_AFTER_MINUTES` | How long a customer is given to reply before the one reminder. Defaults to 30. |
| `FLAG_AFTER_REMINDER_MINUTES` | How long after the reminder a chat with no reply is flagged for the operations desk. Defaults to the same wait as the reminder. |
| `DATABASE_PATH` | Where the SQLite database file is kept. Defaults to `data/ndr_rescue.db` next to the code. |
| `DESK_CONTACT` | How a customer can reach a person at the operations desk. Given in the reply to an angry message. |
| `MODEL_API_KEY` | An Anthropic API key for the language model. Leave it empty to run on the word rules alone. |
| `MODEL_NAME` | Which model reads the messages. Defaults to `claude-haiku-5-5`. |
| `MODEL_TIMEOUT_SECONDS` | How long one model call may take. Defaults to 8. There is no second try. |
| `MODEL_DAILY_CALL_CAP` | The most model calls in one day, counted in Indian time. Defaults to 500. |
| `MODEL_USD_PER_MTOK_IN`, `MODEL_USD_PER_MTOK_OUT` | The model's price per million tokens, used to log what each call cost. Default to 0.10 and 0.50. |
| `TMS_API_KEY` | The API key of the TMS account whose failed deliveries the console shows. `scripts/tester.py` uses the same key. |
| `PILOT_BRANDS` | The brands in the pilot, with commas between them, for example `Brand One,Brand Two`. The timer opens a chat for each failed delivery of these brands in the `TMS_API_KEY` account. With none named, it opens none. |
| `CONSOLE_EMAIL` | The email of the one account that can sign in to the console. Defaults to `desk@dellivery.example`. |
| `CONSOLE_PASSWORD` | That account's password. With none set, nobody can sign in. |
| `DEMO_SIGN_IN` | Set to `1` on a demo site: the sign-in page then has a button that signs in as that account with nothing typed. |
| `CUSTOMER_CHAT_ENABLED` | Set to `1` to switch on the page a customer chats on, at `/chat/` and the chat's id. It has no sign-in: whoever has a chat's link can read that chat and write in it. |

## Check a full conversation

`scripts/tester.py` plays the customer in twelve scripted conversations across four languages: a new delivery, a customer who writes in a different language from the one on the order, a corrected address, an address with a delivery day, paying online, a return, STOP, a demand for money off and an angry message. For each one it creates a fresh failed delivery, runs the conversation through the eval endpoints, then reads the shipment back from the TMS and checks what was written, and that nothing was written before the yes. It also checks that the opening message is in the order's language and that every reply is in the language the customer writes in.

With no key and no network, against the app and a pretend TMS inside one process:

```bash
python scripts/tester.py --in-process
```

Against a running app and the practice TMS. Start the app with the eval endpoints on:

```bash
EVAL_HOOKS_ENABLED=1 uvicorn app.main:app --port 8080
```

In a second terminal:

```bash
TMS_API_KEY=your-practice-key python scripts/tester.py --app-url http://localhost:8080
```

## How the numbers are measured

| Number | How it is measured |
|---|---|
| 2,026 tests pass (26 Dec) | `pytest`. The tests run against a pretend TMS (`tests/fake_tms.py`) that copies what the practice TMS was seen to do, and that can be told to fail, to lose the answer to a write, or to hit its limit |
| 106 checks in twelve scripted conversations | `scripts/tester.py`, described above. It reads each shipment back from the TMS and checks what was written |
| 500 bookings, 500 timeline events | `tests/test_outbox.py`: 500 bookings while the pretend TMS loses answers and the app restarts in between. Every shipment ends with exactly one booking |
| Up to four TMS calls for one conversation | Counted on the pretend TMS: one read to open the chat, one pincode check, one write for the address and one for the delivery |
| The four numbers on the console | Read from the saved event history. The table under "How it works" says what each one counts |
| Cost of a model call | Tokens in and out, times the prices in the settings, saved with each call. The calls made on 26 Dec carried about 2,100 tokens in and 31 out, about $0.0002 each, and took about one second. There is no figure for cost per rescued shipment yet |

These checks were run against the live site and the practice TMS on 24 Dec 2026. Each result was counted from the shipment's timeline in the TMS, not from the app's own records.

| Check | Result |
|---|---|
| One customer says yes eight times, five of them at once | One booking, one timeline event |
| The same delivery is started three times while its yes is being written | One chat, no second write |
| 20 customers chat at once | 20 bookings, one timeline event each. 5 were booked at once. 15 were told "we will confirm" and were booked within 150 seconds, because the TMS allows 30 calls a minute. The slowest opening took 2.0 seconds |
| The app is killed while ten customers say yes | Ten bookings, one timeline event each. Two customers were answered before the kill and eight said yes again after it |
| A customer asks for another slot after the booking | The first booking stands, and the chat is flagged for the desk |

The kill found a gap, fixed on 25 Dec. A customer whose yes was cut off, and who did not write again, was booked but never told. The timer now tells them.

## Run it in a container

```bash
docker build -t ndr-rescue-agent .
docker run --rm -p 8080:8080 -e DATABASE_PATH=/data/ndr_rescue.db -v ndr-rescue-data:/data ndr-rescue-agent
```

## AI usage log

I built this with Claude Code as a pair programmer. The decisions were mine: what to build, where to host it, the budget, and when to commit and deploy.

- **Where AI was used:** the plan, first drafts of almost all the code and tests, the scripts that check the live link, and first drafts of the documents. The Hindi, Hinglish and Tamil reply text was written by AI and has not been reviewed by a native speaker.
- **How it was checked:** I read every file before it was committed. Each part has tests (2,072 in all), and each fix was checked again on the live link with practice shipments, counted from the TMS timeline and not from the app.
- **Where it got things wrong:** a yes cut off by a restart was never answered, found by stopping the live app while ten customers said yes. A closed chat repeated the same sentence to every message, which I caught by chatting as a customer on the live site.
