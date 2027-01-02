// Telegram -> GitHub relay, run as a free Cloudflare Worker (setup: ARTICLE_DETAILS.md).
//
// Telegram calls this Worker the moment a message reaches the bot. The Worker
// starts the "Telegram requests" workflow (.github/workflows/telegram.yml): a
// message with a link gets a detail pack for that article. A 🤖 Queue button under a
// draft, or a reply of just its letter, starts the "X poster" workflow
// (.github/workflows/x_post.yml, X_POSTER.md). A side button on a debate card, or a reply
// to the card with your own line, starts "Debate drafts" (.github/workflows/debates.yml, DEBATES.md).
// It answers Telegram in the same response, so it never needs the bot token.
//
// Worker secrets: GITHUB_TOKEN (fine-grained, Actions: read and write on the repo),
// GITHUB_REPO ("owner/name"), TELEGRAM_CHAT_ID, WEBHOOK_SECRET.
// Optional: GITHUB_REF (default "main").

const HELP = "Send me an article link and I'll reply with a detail pack: facts, figures and draft posts. "
  + "Send a YouTube podcast link and I'll pick its best clip-worthy moments. "
  + "Reply to a What's hot topic with a post's letter (like B) to queue it for X. "
  + "Swipe a debate card to reply to it with your own line, and I'll turn it into posts.";
const YOUTUBE = /^https?:\/\/(?:[\w-]+\.)?(?:youtube\.com|youtu\.be)\//i;

const answer = (payload) => Response.json(payload);
const nothing = () => new Response("ok");

export function firstLink(message) {
  const text = message.text ?? message.caption ?? "";
  for (const entity of message.entities ?? message.caption_entities ?? []) {
    const link = entity.type === "text_link" ? entity.url
      : entity.type === "url" ? text.slice(entity.offset, entity.offset + entity.length) : "";
    if (/^https?:\/\//i.test(link)) return link;
    if (link && entity.type === "url") return `https://${link}`;  // "example.com/post" without a scheme
  }
  return text.match(/https?:\/\/[^\s<>"]+/i)?.[0] ?? "";
}

async function startWorkflow(env, inputs, workflow = "telegram.yml") {
  const response = await fetch(
    `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${workflow}/dispatches`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "telegram-relay",
      },
      body: JSON.stringify({ ref: env.GITHUB_REF || "main", inputs }),
    });
  return response.status;
}

// A reply that is just a take's letter ("B", from the notification's Reply button, or a
// swipe-reply in the chat) queues that take, like its 🤖 Queue button.
const PICK = /^\s*([a-hn1-8])\s*\.?\s*$/i;

// The one draft whose Queue (or Undo) buttons are on a message, and its letters; null
// when the message has none, "several" for a What's hot message with several topics.
export function quotedDraft(quoted) {
  const keys = new Map();
  for (const button of (quoted?.reply_markup?.inline_keyboard ?? []).flat()) {
    const match = /^x([ac]):([0-9a-f]{16}):([A-HN1-8]{1,8})$/.exec(button.callback_data ?? "");
    if (match) keys.set(match[2], (keys.get(match[2]) ?? "") + match[3]);
  }
  if (keys.size > 1) return "several";
  const [entry] = keys;
  return entry ? { key: entry[0], letters: entry[1] } : null;
}

// Debate cards (debates.py card_buttons): "da:<card>:<side>" asks for posts for side 1, 2 or
// 0 (neither); "dx:" is the same button once pressed. Sides are digits, never letters: a
// reply of just a letter queues a news take.
const DEBATE = /^d([ax]):([0-9a-f]{16}):([012])$/;
const MAX_LINE = 1000;   // characters of your own line, as in debates.py

export function quotedDebate(quoted) {
  for (const button of (quoted?.reply_markup?.inline_keyboard ?? []).flat()) {
    const match = DEBATE.exec(button.callback_data ?? "");
    if (match) return match[2];
  }
  return "";
}

const startDebate = (env, key, side, line, messageId) =>
  startWorkflow(env, { key, side, line, message_id: String(messageId ?? "") }, "debates.yml").catch(() => 0);

async function onDebateReply(message, key, reply, env) {
  const text = (message.text ?? "").trim();
  if (!text) return reply("Type your line as text: I can't read voice notes or pictures here yet.");
  const side = /^([012])\s*\.?$/.exec(text)?.[1];
  if (!side && text.length < 8) {
    return reply("That's too short to work from. Reply with a full line, or tap a side on the card.");
  }
  const status = await startDebate(env, key, side ?? "own", side ? "" : text.slice(0, MAX_LINE),
    message.reply_to_message.message_id);
  if (status !== 204) {
    return reply(`⚠️ Not started: GitHub answered ${status || "nothing"}. Check the relay's GitHub token, then try again.`);
  }
  return reply(side ? "✍️ Writing posts for that side. They'll arrive here in a minute or two."
    : "✍️ Turning your line into posts. They'll arrive here in a minute or two.");
}

async function onDebateButton(callback, message, [, state, key, side], toast, env) {
  if (state === "x") return toast("Already on it: those posts arrive in a minute or two.");
  const status = await startDebate(env, key, side, "", message.message_id);
  if (status !== 204) {
    return toast(`⚠️ Not started: GitHub answered ${status || "nothing"}. `
      + "Check the relay's GitHub token, then tap again.", true);
  }
  const keyboard = message.reply_markup?.inline_keyboard ?? [];
  if (!keyboard.length) return toast("✍️ Writing posts for that side");
  return answer({
    method: "editMessageReplyMarkup", chat_id: message.chat.id, message_id: message.message_id,
    reply_markup: { inline_keyboard: keyboard.map((row) => row.map((button) => (button.callback_data === callback.data
      ? { text: `✍️ ${button.text}`, callback_data: `dx:${key}:${side}` } : button))) },
  });
}

async function onPick(message, choice, reply, env) {
  const quoted = message.reply_to_message;
  const draft = quotedDraft(quoted);
  if (draft === "several") {
    return reply("That message has several topics: tap the 🤖 Queue button under the one you want.");
  }
  if (draft && !draft.letters.includes(choice)) {
    return reply(`⚠️ That draft has no ${choice}: its Queue buttons are ${[...draft.letters].join(", ")}.`);
  }
  if (!draft && !/^[A-HN]$/.test(choice)) {
    return reply("To queue a numbered draft, swipe its message to reply to it, or tap its 🤖 Queue button.");
  }
  // Without a quoted draft, the X poster takes the newest What's hot topic sent before this reply,
  // or before the quoted message (one that came without its buttons).
  const status = await startWorkflow(env, {
    action: "approve", key: draft ? draft.key : "latest", choice,
    message_id: draft ? String(quoted.message_id ?? "") : "", sent_at: String(quoted?.date ?? message.date ?? ""),
  }, "x_post.yml").catch(() => 0);
  if (status !== 204) {
    return reply(`⚠️ Not queued: GitHub answered ${status || "nothing"}. Check the relay's GitHub token, then try again.`);
  }
  return reply(`⏳ Queueing ${choice === "N" ? "it" : choice} for X. A message with the story and an Undo button follows.`);
}

async function onMessage(message, env) {
  if (String(message.chat?.id) !== String(env.TELEGRAM_CHAT_ID)) return nothing();  // strangers get no reply
  const reply = (text) => answer({
    method: "sendMessage", chat_id: message.chat.id, text,
    reply_parameters: { message_id: message.message_id, allow_sending_without_reply: true },
    link_preview_options: { is_disabled: true },
  });
  // Before anything reads the text: a reply to a debate card never queues a news take.
  const debate = quotedDebate(message.reply_to_message);
  if (debate && !firstLink(message)) return onDebateReply(message, debate, reply, env);
  const pick = PICK.exec(message.text ?? "");
  if (pick) return onPick(message, pick[1].toUpperCase(), reply, env);
  const link = firstLink(message);
  if (!link) return reply(HELP);
  if (link.length > 2000) return reply("⚠️ That link is too long to process.");
  const status = await startWorkflow(env, { url: link }).catch(() => 0);
  const started = YOUTUBE.test(link)
    ? "⏳ Watching the episode. The best moments will arrive here in a few minutes (longer for long episodes)."
    : "⏳ Reading the article. The detail pack will arrive here in a minute or two.";
  return reply(status === 204
    ? started
    : `⚠️ Could not start the run (GitHub answered ${status || "nothing"}). Check the relay's GitHub token.`);
}

// 🤖 Queue buttons (newsbot.queue_row): "xa:<draft>:<letter>" queues that take for X,
// "xc:<draft>:<letters>" (the Undo button that replaces the row) takes it back.
// Letters are takes in a news draft (N: the news post alone); digits are the numbered
// drafts of a Takes or detail-pack message.
const QUEUE = /^xa:([0-9a-f]{16}):([A-HN1-8])$/;
const UNDO = /^xc:([0-9a-f]{16}):([A-HN1-8]{1,8})$/;

// Keep the labels in step with newsbot.queue_row, which sends the first row.
export function queueRow(key, letters) {
  return [...letters].map((letter) => ({
    text: letter === "N" ? "🤖 Queue for X" : `🤖 Queue ${letter}`, callback_data: `xa:${key}:${letter}`,
  }));
}

export function undoRow(key, choice, letters) {
  const what = choice === "N" ? "Queued for X" : `Queued ${choice} for X`;
  return [{ text: `⏳ ${what} · tap to undo`, callback_data: `xc:${key}:${letters}` }];
}

const queueButton = (button, key) => /^x[ac]:/.test(button.callback_data ?? "") && button.callback_data.slice(3, 19) === key;

async function onButton(callback, env) {
  const message = callback.message;
  if (String(message?.chat?.id) !== String(env.TELEGRAM_CHAT_ID)) return nothing();  // strangers get no reply
  const toast = (text, show_alert = false) => answer({
    method: "answerCallbackQuery", callback_query_id: callback.id, text, show_alert,
  });
  const data = callback.data ?? "";
  const hot = /^hf:(redo|more|skip|weak):([0-9a-f]{16})$/.exec(data);
  if (hot) {
    const status = await startWorkflow(env, { action: hot[1], key: hot[2] }, "hot_feedback.yml").catch(() => 0);
    if (status !== 204) return toast("Could not start feedback workflow. Please retry.", true);
    const rows = message.reply_markup?.inline_keyboard ?? [];
    if (hot[1] !== "redo" && rows.flat().some((b) => b.callback_data === data)) {
      // Tick the one that counts: a later tap on another button replaces it.
      const label = (b) => (b.callback_data === data ? "✅ " : "") + b.text.replace(/^✅ /, "");
      return answer({
        method: "editMessageReplyMarkup", chat_id: message.chat.id, message_id: message.message_id,
        reply_markup: { inline_keyboard: rows.map((row) => row.map((b) => (
          /^hf:(more|skip|weak):/.test(b.callback_data ?? "") ? { ...b, text: label(b) } : b))) },
      });
    }
    return toast({ redo: "Requesting fresh drafts", more: "Requesting more like this",
      skip: "Requesting fewer similar topics", weak: "Noted: good topic, weak drafts" }[hot[1]]);
  }
  const debate = DEBATE.exec(data);
  if (debate) return onDebateButton(callback, message, debate, toast, env);
  const queue = QUEUE.exec(data);
  const undo = UNDO.exec(data);
  if (!queue && !undo) {
    return toast(data === "x-done" ? "The X poster is done with this one." : "This button is no longer in use");
  }
  const key = (queue ?? undo)[1];
  const keyboard = message.reply_markup?.inline_keyboard ?? [];
  const row = keyboard.find((buttons) => buttons.some((button) => queueButton(button, key)));
  const status = await startWorkflow(env, {
    action: queue ? "approve" : "cancel", key, choice: queue ? queue[2] : "", message_id: String(message.message_id ?? ""),
  }, "x_post.yml").catch(() => 0);
  if (status !== 204) {
    return toast(`⚠️ Not ${queue ? "queued" : "undone"}: GitHub answered ${status || "nothing"}. `
      + "Check the relay's GitHub token, then tap again.", true);
  }
  // A message over 48 hours old comes without its buttons: keep them as they are.
  if (!row) return toast(queue ? "⏳ Queued for X" : "Taken off the X queue");
  const letters = queue
    ? row.map((button) => button.callback_data?.split(":")[2] ?? "").filter((letter) => /^[A-HN1-8]$/.test(letter)).join("")
    : undo[2];
  const swapped = queue ? undoRow(key, queue[2], letters || queue[2]) : queueRow(key, letters);
  return answer({
    method: "editMessageReplyMarkup", chat_id: message.chat.id, message_id: message.message_id,
    reply_markup: { inline_keyboard: keyboard.map((buttons) => (buttons === row ? swapped : buttons)) },
  });
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("Telegram relay is running.");
    if (!env.WEBHOOK_SECRET || request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("forbidden", { status: 403 });
    }
    let update;
    try {
      update = await request.json();
    } catch {
      return nothing();
    }
    // Always answer 200 from here on: any other status makes Telegram resend the update.
    try {
      if (update.callback_query) return await onButton(update.callback_query, env);
      if (update.message) return await onMessage(update.message, env);
    } catch (error) {
      console.error("relay failed:", error?.message);
    }
    return nothing();
  },
};
