import assert from "node:assert/strict";
import test from "node:test";
import worker, { firstLink, quotedDebate, quotedDraft } from "../relay/worker.js";

const ENV = { GITHUB_TOKEN: "gh-token", GITHUB_REPO: "owner/repo", TELEGRAM_CHAT_ID: "123", WEBHOOK_SECRET: "s3cret" };

async function send(update, { secret = "s3cret", github = 204, env = ENV } = {}) {
  const calls = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, auth: init.headers.Authorization, body: JSON.parse(init.body) });
    return new Response(null, { status: github });
  };
  try {
    const response = await worker.fetch(new Request("https://relay.test/", {
      method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": secret }, body: JSON.stringify(update),
    }), env);
    const text = await response.text();
    return { status: response.status, reply: text.startsWith("{") ? JSON.parse(text) : null, calls };
  } finally {
    globalThis.fetch = realFetch;
  }
}

const message = (text, extra = {}) => ({ update_id: 1, message: { message_id: 9, chat: { id: 123 }, text, ...extra } });
const button = (data) => ({
  update_id: 77, callback_query: { id: "cb1", data, from: { id: 123 }, message: { chat: { id: 123 } } },
});

test("a link starts the detail-pack workflow and is acknowledged at once", async () => {
  const { status, reply, calls } = await send(message("look https://lab.test/post?a=1 nice"));
  assert.equal(status, 200);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.github.com/repos/owner/repo/actions/workflows/telegram.yml/dispatches");
  assert.equal(calls[0].auth, "Bearer gh-token");
  assert.deepEqual(calls[0].body, { ref: "main", inputs: { url: "https://lab.test/post?a=1" } });
  assert.equal(reply.method, "sendMessage");
  assert.equal(reply.chat_id, 123);
  assert.equal(reply.reply_parameters.message_id, 9);
  assert.match(reply.text, /^⏳/);
});

test("links are found in hidden links, captions and bare domains", () => {
  assert.equal(firstLink({ text: "read this", entities: [{ type: "text_link", offset: 0, length: 4, url: "https://a.test/x" }] }),
    "https://a.test/x");
  assert.equal(firstLink({ caption: "pic https://b.test/y", caption_entities: [{ type: "url", offset: 4, length: 16 }] }),
    "https://b.test/y");
  assert.equal(firstLink({ text: "c.test/z", entities: [{ type: "url", offset: 0, length: 8 }] }), "https://c.test/z");
  assert.equal(firstLink({ text: "no link here" }), "");
});

test("a message without a link gets help and starts nothing", async () => {
  const { reply, calls } = await send(message("/start"));
  assert.equal(calls.length, 0);
  assert.match(reply.text, /article link/);
});

test("other chats and wrong secrets are ignored", async () => {
  const stranger = await send(message("https://lab.test/post", { chat: { id: 999 } }));
  assert.deepEqual([stranger.status, stranger.reply, stranger.calls.length], [200, null, 0]);
  const forged = await send(message("https://lab.test/post"), { secret: "guess" });
  assert.deepEqual([forged.status, forged.calls.length], [403, 0]);
  const unset = await send(message("https://lab.test/post"), { secret: "", env: { ...ENV, WEBHOOK_SECRET: "" } });
  assert.equal(unset.status, 403);
});

test("a GitHub failure is reported in the chat", async () => {
  const { status, reply } = await send(message("https://lab.test/post"), { github: 401 });
  assert.equal(status, 200);
  assert.match(reply.text, /401/);
});

test("a leftover button press is answered and starts nothing", async () => {
  const { reply, calls } = await send(button("old-button"));
  assert.equal(calls.length, 0);
  assert.deepEqual([reply.method, reply.callback_query_id], ["answerCallbackQuery", "cb1"]);
});

const KEY = "0123456789abcdef";
const draftButtons = () => [
  [{ text: "🤖 Queue A", callback_data: `xa:${KEY}:A` }, { text: "🤖 Queue B", callback_data: `xa:${KEY}:B` }],
  [{ text: "✅ Post A on X", url: "https://x.com/intent/tweet?text=a" }],
  [{ text: "📖 Read article", url: "https://lab.test/post" }],
];
const tap = (data, keyboard = draftButtons(), chat = 123) => ({
  update_id: 78, callback_query: { id: "cb2", data, from: { id: 123 },
    message: { message_id: 55, chat: { id: chat }, reply_markup: { inline_keyboard: keyboard } } },
});

test("Queue starts the X poster and swaps its row for Undo", async () => {
  const { reply, calls } = await send(tap(`xa:${KEY}:B`));
  assert.equal(calls[0].url, "https://api.github.com/repos/owner/repo/actions/workflows/x_post.yml/dispatches");
  assert.deepEqual(calls[0].body.inputs, { action: "approve", key: KEY, choice: "B", message_id: "55" });
  assert.deepEqual([reply.method, reply.chat_id, reply.message_id], ["editMessageReplyMarkup", 123, 55]);
  const rows = reply.reply_markup.inline_keyboard;
  assert.deepEqual(rows[0], [{ text: "⏳ Queued B for X · tap to undo", callback_data: `xc:${KEY}:AB` }]);
  assert.deepEqual(rows.slice(1), draftButtons().slice(1));   // Post on X and Read article stay
});

test("Undo takes it back and brings the Queue buttons back", async () => {
  const queued = [[{ text: "⏳", callback_data: `xc:${KEY}:AB` }], ...draftButtons().slice(1)];
  const { reply, calls } = await send(tap(`xc:${KEY}:AB`, queued));
  assert.deepEqual(calls[0].body.inputs, { action: "cancel", key: KEY, choice: "", message_id: "55" });
  assert.deepEqual(reply.reply_markup.inline_keyboard, draftButtons());
});

test("a failed Queue keeps the buttons and says so", async () => {
  const { reply } = await send(tap(`xa:${KEY}:A`), { github: 403 });
  assert.equal(reply.method, "answerCallbackQuery");
  assert.equal(reply.show_alert, true);
  assert.match(reply.text, /403/);
});

test("Queue taps from other chats or with bad data start nothing", async () => {
  const stranger = await send(tap(`xa:${KEY}:A`, draftButtons(), 999));
  assert.deepEqual([stranger.reply, stranger.calls.length], [null, 0]);
  for (const data of [`xa:${KEY}:Z`, "xa:nothex:A", `xa:${KEY}:A;x`]) {
    const { reply, calls } = await send(tap(data));
    assert.equal(calls.length, 0);
    assert.equal(reply.method, "answerCallbackQuery");
  }
});

test("an old message without buttons is queued and only answered", async () => {
  const { reply, calls } = await send(tap(`xa:${KEY}:A`, []));
  assert.equal(calls.length, 1);
  assert.equal(reply.method, "answerCallbackQuery");
});

test("in a What's hot message only the tapped topic's Queue row changes", async () => {
  const SECOND = "fedcba9876543210";
  const keyboard = [
    [{ text: "🤖 Queue A", callback_data: `xa:${KEY}:A` }, { text: "🤖 Queue B", callback_data: `xa:${KEY}:B` }],
    [{ text: "✅ Post 1A on X", url: "https://x.com/intent/tweet?text=1a" }],
    [{ text: "🤖 Queue A", callback_data: `xa:${SECOND}:A` }, { text: "🤖 Queue B", callback_data: `xa:${SECOND}:B` },
      { text: "🤖 Queue C", callback_data: `xa:${SECOND}:C` }],
    [{ text: "✅ Post 2A on X", url: "https://x.com/intent/tweet?text=2a" }],
  ];
  const { reply, calls } = await send(tap(`xa:${SECOND}:C`, keyboard));
  assert.deepEqual(calls[0].body.inputs, { action: "approve", key: SECOND, choice: "C", message_id: "55" });
  const rows = reply.reply_markup.inline_keyboard;
  assert.deepEqual(rows[2], [{ text: "⏳ Queued C for X · tap to undo", callback_data: `xc:${SECOND}:ABC` }]);
  assert.deepEqual([rows[0], rows[1], rows[3]], [keyboard[0], keyboard[1], keyboard[3]]);
  const undone = await send(tap(`xc:${SECOND}:ABC`, rows));
  assert.deepEqual(undone.reply.reply_markup.inline_keyboard, keyboard);
});

test("numbered Queue buttons of a Takes message work like lettered ones", async () => {
  const keyboard = [[{ text: "🤖 Queue 1", callback_data: `xa:${KEY}:1` }, { text: "🤖 Queue 2", callback_data: `xa:${KEY}:2` }]];
  const { reply, calls } = await send(tap(`xa:${KEY}:2`, keyboard));
  assert.equal(calls[0].body.inputs.choice, "2");
  assert.deepEqual(reply.reply_markup.inline_keyboard[0], [{ text: "⏳ Queued 2 for X · tap to undo", callback_data: `xc:${KEY}:12` }]);
  const undone = await send(tap(`xc:${KEY}:12`, reply.reply_markup.inline_keyboard));
  assert.deepEqual(undone.reply.reply_markup.inline_keyboard, keyboard);
});

// Queueing by replying with a take's letter (from the notification's Reply button).
const pick = (text, extra = {}) => message(text, { date: 1765000000, ...extra });

test("a bare letter queues the newest news draft before the reply", async () => {
  const { reply, calls } = await send(pick(" b "));
  assert.equal(calls[0].url, "https://api.github.com/repos/owner/repo/actions/workflows/x_post.yml/dispatches");
  assert.deepEqual(calls[0].body.inputs,
    { action: "approve", key: "latest", choice: "B", message_id: "", sent_at: "1765000000" });
  assert.equal(reply.method, "sendMessage");
  assert.match(reply.text, /^⏳ Queueing B for X/);
});

test("a letter quoting a draft queues that draft", async () => {
  const quoted = { message_id: 55, date: 1764990000, reply_markup: { inline_keyboard: draftButtons() } };
  const { calls } = await send(pick("A", { reply_to_message: quoted }));
  assert.deepEqual(calls[0].body.inputs,
    { action: "approve", key: KEY, choice: "A", message_id: "55", sent_at: "1764990000" });
});

test("a quoted message without buttons is looked up by its own time", async () => {
  const { calls } = await send(pick("N", { reply_to_message: { message_id: 50, date: 1764980000 } }));
  assert.deepEqual(calls[0].body.inputs,
    { action: "approve", key: "latest", choice: "N", message_id: "", sent_at: "1764980000" });
});

test("letters a draft doesn't have, numbers without a quote and What's hot are refused", async () => {
  const quoted = { message_id: 55, date: 1, reply_markup: { inline_keyboard: draftButtons() } };
  const missing = await send(pick("C", { reply_to_message: quoted }));
  assert.deepEqual([missing.calls.length, /no C/.test(missing.reply.text)], [0, true]);
  const number = await send(pick("2"));
  assert.deepEqual([number.calls.length, /swipe/.test(number.reply.text)], [0, true]);
  const hot = { message_id: 56, date: 1, reply_markup: { inline_keyboard: [
    [{ text: "🤖 Queue A", callback_data: `xa:${KEY}:A` }], [{ text: "🤖 Queue A", callback_data: "xa:fedcba9876543210:A" }]] } };
  const several = await send(pick("A", { reply_to_message: hot }));
  assert.deepEqual([several.calls.length, /several topics/.test(several.reply.text)], [0, true]);
});

test("only a lone letter is a pick; other chats and GitHub failures are handled", async () => {
  for (const text of ["ab", "A B", "Z", "hello"]) {
    const { calls, reply } = await send(pick(text));
    assert.equal(calls.length, 0);
    assert.match(reply.text, /article link/);
  }
  const stranger = await send(pick("A", { chat: { id: 999 } }));
  assert.deepEqual([stranger.reply, stranger.calls.length], [null, 0]);
  const failed = await send(pick("A"), { github: 401 });
  assert.match(failed.reply.text, /Not queued.*401/);
});

test("quotedDraft reads the key and letters from Queue or Undo buttons", () => {
  assert.deepEqual(quotedDraft({ reply_markup: { inline_keyboard: draftButtons() } }), { key: KEY, letters: "AB" });
  assert.deepEqual(quotedDraft({ reply_markup: { inline_keyboard: [[{ text: "⏳", callback_data: `xc:${KEY}:ABC` }]] } }),
    { key: KEY, letters: "ABC" });
  assert.equal(quotedDraft({ text: "no buttons" }), null);
  assert.equal(quotedDraft(undefined), null);
});

// Debate cards (debates.py).
const debateButtons = () => [
  [{ text: "1 · Bash is enough", callback_data: `da:${KEY}:1` }],
  [{ text: "2 · Dedicated tools win", callback_data: `da:${KEY}:2` }],
  [{ text: "✋ Neither", callback_data: `da:${KEY}:0` }],
  [{ text: "💬 Read the thread", url: "https://news.ycombinator.com/item?id=11" }],
];
const DEBATES = "https://api.github.com/repos/owner/repo/actions/workflows/debates.yml/dispatches";
const card = (keyboard = debateButtons()) => ({ message_id: 70, date: 1764990000, reply_markup: { inline_keyboard: keyboard } });

test("tapping a side on a debate card asks for its posts and marks the button", async () => {
  const { reply, calls } = await send(tap(`da:${KEY}:2`, debateButtons()));
  assert.deepEqual([calls.length, calls[0].url], [1, DEBATES]);
  assert.deepEqual(calls[0].body.inputs, { key: KEY, side: "2", line: "", message_id: "55" });
  const rows = reply.reply_markup.inline_keyboard;
  assert.deepEqual(rows[1], [{ text: "✍️ 2 · Dedicated tools win", callback_data: `dx:${KEY}:2` }]);
  assert.deepEqual([rows[0], rows[2], rows[3]], [debateButtons()[0], debateButtons()[2], debateButtons()[3]]);
  const again = await send(tap(`dx:${KEY}:2`, rows));   // a second tap must not send the posts twice
  assert.deepEqual([again.calls.length, again.reply.method], [0, "answerCallbackQuery"]);
});

test("a failed debate tap keeps the buttons and says so", async () => {
  const { reply } = await send(tap(`da:${KEY}:1`, debateButtons()), { github: 403 });
  assert.deepEqual([reply.method, reply.show_alert], ["answerCallbackQuery", true]);
  assert.match(reply.text, /403/);
});

test("replying to a debate card sends your line, cut to its limit", async () => {
  const { reply, calls } = await send(pick("  Bash is enough, stop adding tools  ", { reply_to_message: card() }));
  assert.deepEqual([calls.length, calls[0].url], [1, DEBATES]);
  assert.deepEqual(calls[0].body.inputs, { key: KEY, side: "own", line: "Bash is enough, stop adding tools", message_id: "70" });
  assert.match(reply.text, /^✍️/);
  const long = await send(pick("x".repeat(3000), { reply_to_message: card() }));
  assert.equal(long.calls[0].body.inputs.line.length, 1000);
});

test("a digit in reply to a debate card picks that side", async () => {
  const pressed = debateButtons().map((row) => row.map((b) => ({ ...b, callback_data: b.callback_data?.replace("da:", "dx:") })));
  for (const keyboard of [debateButtons(), pressed]) {
    const { calls } = await send(pick("2", { reply_to_message: card(keyboard) }));
    assert.deepEqual([calls[0].url, calls[0].body.inputs.side, calls[0].body.inputs.line], [DEBATES, "2", ""]);
  }
});

test("a reply to a debate card never queues a post for X", async () => {
  for (const text of ["A", "b", "N", "7", "ok"]) {
    const { reply, calls } = await send(pick(text, { reply_to_message: card() }));
    assert.equal(calls.length, 0, text);
    assert.match(reply.text, /too short/);
  }
  const voice = await send(pick(undefined, { reply_to_message: card(), voice: { file_id: "v" } }));
  assert.deepEqual([voice.calls.length, /as text/.test(voice.reply.text)], [0, true]);
});

test("a link in reply to a debate card still gets a detail pack; strangers get nothing", async () => {
  const { calls } = await send(pick("https://lab.test/post", { reply_to_message: card() }));
  assert.match(calls[0].url, /telegram\.yml/);
  const stranger = await send(pick("Bash is enough for me", { reply_to_message: card(), chat: { id: 999 } }));
  assert.deepEqual([stranger.reply, stranger.calls.length], [null, 0]);
  const tapped = await send(tap(`da:${KEY}:1`, debateButtons(), 999));
  assert.deepEqual([tapped.reply, tapped.calls.length], [null, 0]);
});

test("quotedDebate finds a card by its buttons and ignores other messages", () => {
  assert.equal(quotedDebate(card()), KEY);
  assert.equal(quotedDebate({ reply_markup: { inline_keyboard: draftButtons() } }), "");
  assert.equal(quotedDebate(undefined), "");
});

test("debate posts are queued by button or by replying with their number", async () => {
  const posts = [
    [1, 2, 3].map((n) => ({ text: `🤖 Queue ${n}`, callback_data: `xa:${KEY}:${n}` })),
    [{ text: "✅ Post 1 on X", url: "https://x.com/intent/tweet?text=1" }],
    [{ text: "💬 Read the thread", url: "https://news.ycombinator.com/item?id=11" }],
  ];
  const tapped = await send(tap(`xa:${KEY}:3`, posts));
  assert.match(tapped.calls[0].url, /x_post\.yml/);
  assert.deepEqual(tapped.calls[0].body.inputs, { action: "approve", key: KEY, choice: "3", message_id: "55" });
  const undone = await send(tap(`xc:${KEY}:123`, tapped.reply.reply_markup.inline_keyboard));
  assert.deepEqual(undone.reply.reply_markup.inline_keyboard, posts);
  const replied = await send(pick("2", { reply_to_message: { message_id: 80, date: 1, reply_markup: { inline_keyboard: posts } } }));
  assert.match(replied.calls[0].url, /x_post\.yml/);
  assert.equal(replied.calls[0].body.inputs.choice, "2");
});

test("discussion feedback dispatches only validated card actions", async () => {
  const key = "abcd1234abcd1234";
  for (const action of ["more", "skip", "weak", "redo"]) {
    const { calls, reply } = await send(button(`hf:${action}:${key}`));
    assert.equal(calls.length, 1);
    assert.match(calls[0].url, /hot_feedback\.yml\/dispatches$/);
    assert.deepEqual(calls[0].body.inputs, { action, key });
    assert.equal(reply.show_alert, false);
  }
  assert.equal((await send(button("hf:more:bad"))).calls.length, 0);
  const tap = button(`hf:weak:${key}`);
  tap.callback_query.message.reply_markup = { inline_keyboard: [
    [{ text: "✅ Post A on X", url: "https://x.com" }],
    [{ text: "🔄 Regenerate", callback_data: `hf:redo:${key}` }, { text: "🔥 More like this", callback_data: `hf:more:${key}` }],
    [{ text: "✅ 👎 Skip topic", callback_data: `hf:skip:${key}` }, { text: "✍️ Weak drafts", callback_data: `hf:weak:${key}` }]] };
  const ticked = (await send(tap)).reply;
  assert.equal(ticked.method, "editMessageReplyMarkup");
  assert.deepEqual(ticked.reply_markup.inline_keyboard.flat().map((b) => b.text),
    ["✅ Post A on X", "🔄 Regenerate", "🔥 More like this", "👎 Skip topic", "✅ ✍️ Weak drafts"]);
  assert.equal((await send(tap, { github: 403 })).reply.show_alert, true);   // not started: nothing is ticked
  assert.equal((await send(button(`hf:redo:${key}`), { github: 403 })).reply.show_alert, true);
});
