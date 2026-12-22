import { Context } from "grammy";
import { ParsedMessage } from "../ai/brain";
import {
  logTransaction, getGoals, createGoal, getSpendingSummary,
  getDailyStatus, completeDailyGoal, completeGoalByTitle,
  setNetWorth, getNetWorth, logIncome,
  getTradingSignal, getBusinesses,
} from "../services/finance";
import {
  createNote, getNotes,
  createTodo, getTodos, completeTodo, hoursElapsed,
  ensureDefaultNotebook, getNotebooks,
} from "../services/notesAndTodos";
import { awardXP, buildXPMessage } from "../services/gamification";
import { config } from "../config";

const userId = config.defaultUserId;

// ── Notebook session state ────────────────────────────────────────────────────
// Keyed by Telegram chat ID (string). Cleared after each completed action.
type NoteSession =
  | { step: "pick_action" }
  | { step: "pick_notebook_for_add" }
  | { step: "enter_note"; notebookId: string; notebookName: string }
  | { step: "pick_notebook_for_view" };

const noteSessions = new Map<string, NoteSession>();

// ── Helpers ───────────────────────────────────────────────────────────────────

const DIFFICULTY_EMOJI: Record<string, string> = {
  EASY: "🟢", MEDIUM: "🟡", HARD: "🔴",
};

function levelUpMsg(result: any): string {
  return `\n\n🎉 *LEVEL UP!* You are now *Level ${result.newLevel}* — ${result.levelTitle}`;
}

function progressBar(pct: number): string {
  const filled = Math.round(Math.min(100, pct) / 10);
  return "█".repeat(filled) + "░".repeat(10 - filled);
}

function formatZAR(n: number): string {
  return `R${Math.abs(n).toLocaleString("en-ZA", { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;
}

function getChatId(ctx: Context): string {
  return String(ctx.chat?.id ?? "unknown");
}

// ── Main dispatch ─────────────────────────────────────────────────────────────

export async function handleParsed(ctx: Context, parsed: ParsedMessage) {
  console.log(`[HANDLER] intent=${parsed.intent} userId=${userId}`);

  if (!userId) {
    await ctx.reply("⚠️ DEFAULT_USER_ID is not set in .env — the bot doesn't know who you are.");
    return;
  }

  const chatId = getChatId(ctx);
  const session = noteSessions.get(chatId);

  // ── Intercept raw text for active notebook sessions ───────────────────────
  if (session) {
    const raw = (ctx.message?.text ?? "").trim();

    // Allow "cancel" to bail out of any step
    if (raw.toLowerCase() === "cancel") {
      noteSessions.delete(chatId);
      await ctx.reply("❌ Cancelled.", { parse_mode: "Markdown" });
      return;
    }

    // Step 1: user picks add or view
    if (session.step === "pick_action") {
      if (raw === "1") {
        await sendNotebookList(ctx, "pick_notebook_for_add");
      } else if (raw === "2") {
        await sendNotebookList(ctx, "pick_notebook_for_view");
      } else {
        await ctx.reply(
          "Reply *1* to add a note or *2* to view notes, or _cancel_.",
          { parse_mode: "Markdown" }
        );
      }
      return;
    }

    // Step 2: user picks a notebook number
    if (session.step === "pick_notebook_for_add" || session.step === "pick_notebook_for_view") {
      const idx = parseInt(raw, 10);
      if (!isNaN(idx) && idx >= 1) {
        try {
          const notebooks = await getNotebooks(userId);
          const nb = notebooks[idx - 1];
          if (!nb) {
            await ctx.reply(`Please enter a number between 1 and ${notebooks.length}.`);
            return;
          }
          if (session.step === "pick_notebook_for_add") {
            noteSessions.set(chatId, { step: "enter_note", notebookId: nb.id, notebookName: nb.name });
            await ctx.reply(
              `📓 *${nb.emoji ?? "📓"} ${nb.name}*\n\nType your note now, or _cancel_ to abort.`,
              { parse_mode: "Markdown" }
            );
          } else {
            noteSessions.delete(chatId);
            await showNotebookNotes(ctx, nb.id, nb.name, nb.emoji);
          }
        } catch (err: any) {
          console.error("[HANDLER] notebook pick error:", err?.message);
          noteSessions.delete(chatId);
          await ctx.reply("❌ Something went wrong. Try again.");
        }
        return;
      }
      // Non-numeric input while waiting for selection
      await ctx.reply("Please reply with a notebook number, or _cancel_ to abort.", { parse_mode: "Markdown" });
      return;
    }

    // Step 3: user types the note content
    if (session.step === "enter_note") {
      const content = raw;
      try {
        await createNote(userId, content, session.notebookId);
        noteSessions.delete(chatId);
        await ctx.reply(
          `📝 Saved to *${session.notebookName}*:\n"${content}"\n\nType *notes* to view or add more.`,
          { parse_mode: "Markdown" }
        );
      } catch (err: any) {
        console.error("[HANDLER] addNote error:", err?.message);
        noteSessions.delete(chatId);
        await ctx.reply("❌ Couldn't save that note. Try again.");
      }
      return;
    }
  }

  // ── Normal intent dispatch ────────────────────────────────────────────────
  switch (parsed.intent) {
    case "LOG_EXPENSE":     return handleLogExpense(ctx, parsed);
    case "LOG_INCOME":      return handleLogIncome(ctx, parsed);
    case "SET_GOAL":        return handleSetGoal(ctx, parsed);
    case "QUERY_GOALS":     return handleQueryGoals(ctx);
    case "QUERY_SPENDING":  return handleQuerySpending(ctx);
    case "SET_NET_WORTH":   return handleSetNetWorth(ctx, parsed);
    case "QUERY_NET_WORTH": return handleQueryNetWorth(ctx);
    case "QUERY_SIGNALS":   return handleSignals(ctx, parsed);
    case "DAILY_COMPLETE":  return handleDailyComplete(ctx, parsed);
    case "DAILY_STATUS":    return handleDailyStatus(ctx);
    case "CLAIM_GOAL_XP":   return handleClaimGoalXp(ctx, parsed);
    case "ADD_NOTE":        return handleAddNote(ctx, parsed);
    case "QUERY_NOTES":     return handleQueryNotes(ctx);
    case "ADD_TODO":        return handleAddTodo(ctx, parsed);
    case "QUERY_TODOS":     return handleQueryTodos(ctx);
    case "DONE_TODO":       return handleDoneTodo(ctx, parsed);
    case "QUERY_BUSINESSES": return handleQueryBusinesses(ctx);
    case "HELP":            return handleHelp(ctx);
    default:
      await ctx.reply(parsed.replyText || "Type *help* to see commands.", { parse_mode: "Markdown" });
  }
}

// ── Notebook helpers ──────────────────────────────────────────────────────────

async function sendNotebookList(ctx: Context, sessionStep: "pick_notebook_for_add" | "pick_notebook_for_view") {
  const chatId = getChatId(ctx);
  try {
    const notebooks = await getNotebooks(userId);
    if (!notebooks.length) {
      // No notebooks yet — if adding, go straight to creating a note in General
      if (sessionStep === "pick_notebook_for_add") {
        const notebookId = await ensureDefaultNotebook(userId);
        noteSessions.set(chatId, { step: "enter_note", notebookId, notebookName: "General" });
        await ctx.reply(
          `📓 *General* (created for you)\n\nType your note now, or _cancel_ to abort.`,
          { parse_mode: "Markdown" }
        );
      } else {
        noteSessions.delete(chatId);
        await ctx.reply("You have no notebooks yet.\n\nTry: *note: buy milk* to add your first note.");
      }
      return;
    }
    const lines = notebooks.map((nb: any, i: number) =>
      `${i + 1}. ${nb.emoji ?? "📓"} *${nb.name}* (${nb._count?.notes ?? 0} notes)`
    );
    const prompt = sessionStep === "pick_notebook_for_add"
      ? "Which notebook do you want to add to?"
      : "Which notebook do you want to view?";
    noteSessions.set(chatId, { step: sessionStep });
    await ctx.reply(
      `📚 *Your Notebooks*\n\n${lines.join("\n")}\n\n${prompt}\nReply with a number, or _cancel_.`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] listNotebooks error:", err?.message);
    await ctx.reply("❌ Couldn't fetch notebooks.");
  }
}

async function showNotebookNotes(ctx: Context, notebookId: string, name: string, emoji?: string | null) {
  try {
    const notes = await getNotes(userId, notebookId);
    if (!notes.length) {
      await ctx.reply(
        `📓 *${emoji ?? "📓"} ${name}* is empty.\n\nType *notes* → *1* to add a note here.`,
        { parse_mode: "Markdown" }
      );
      return;
    }
    const lines = notes.slice(0, 10).map((n: any, i: number) =>
      `${i + 1}. ${n.content}\n   _${new Date(n.createdAt).toLocaleDateString("en-ZA")}_`
    );
    await ctx.reply(
      `📓 *${emoji ?? "📓"} ${name}* (${notes.length} notes)\n\n${lines.join("\n\n")}` +
      (notes.length > 10 ? `\n\n_+${notes.length - 10} more — view all on the dashboard_` : ""),
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] showNotebookNotes error:", err?.message);
    await ctx.reply("❌ Couldn't fetch notes.");
  }
}

// ── Notes handlers ────────────────────────────────────────────────────────────

// "note: buy milk" → skip notebook picker, save to General instantly
async function handleAddNote(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.noteContent) {
    // No content after "note:" — treat same as "notes"
    return handleQueryNotes(ctx);
  }
  try {
    const notebookId = await ensureDefaultNotebook(userId);
    await createNote(userId, parsed.noteContent, notebookId);
    await ctx.reply(
      `📝 Noted in *General*: "${parsed.noteContent}"\n\nType *notes* to browse notebooks.`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] addNote error:", err?.message);
    await ctx.reply("❌ Couldn't save that note.");
  }
}

// "notes" → ask: add (1) or view (2)
async function handleQueryNotes(ctx: Context) {
  const chatId = getChatId(ctx);
  try {
    noteSessions.set(chatId, { step: "pick_action" });
    await ctx.reply(
      `📚 *Notes*\n\nWhat do you want to do?\n\n*1* — Add a note\n*2* — View notes\n\n_cancel_ to go back.`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] queryNotes error:", err?.message);
    await ctx.reply("❌ Couldn't open notes.");
  }
}

// ── Finance handlers ──────────────────────────────────────────────────────────

async function handleLogExpense(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.amount || !parsed.merchant) {
    await ctx.reply("Need an amount and merchant.\nTry: *log R150 Woolworths*", { parse_mode: "Markdown" });
    return;
  }
  try {
    await logTransaction({ userId, amount: parsed.amount, merchant: parsed.merchant, category: parsed.category });
    const xp = await awardXP(userId, "LOG_EXPENSE");
    await ctx.reply(
      `✅ Logged: ${formatZAR(parsed.amount)} at ${parsed.merchant} (${parsed.category ?? "Other"})` +
      (xp.leveledUp ? levelUpMsg(xp) : ""),
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] logExpense error:", err?.response?.data ?? err?.message ?? err);
    await ctx.reply(`❌ Couldn't save that transaction.\nError: ${err?.message ?? "unknown"}`);
  }
}

async function handleLogIncome(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.amount) {
    await ctx.reply("Need an amount.\nTry: *income R5000 salary*", { parse_mode: "Markdown" });
    return;
  }
  try {
    await logIncome({ userId, amount: parsed.amount, merchant: parsed.merchant ?? "Income" });
    await awardXP(userId, "LOG_EXPENSE");
    await ctx.reply(
      `💰 Income logged: ${formatZAR(parsed.amount)}\nNet worth updated automatically.`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] logIncome error:", err?.response?.data ?? err?.message ?? err);
    await ctx.reply(`❌ Couldn't log income.\nError: ${err?.message ?? "unknown"}`);
  }
}

async function handleSetNetWorth(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.amount) {
    await ctx.reply("Need an amount.\nTry: *set net worth R50000*", { parse_mode: "Markdown" });
    return;
  }
  try {
    const nw = await setNetWorth({ userId, baseValue: parsed.amount });
    await ctx.reply(
      `💎 Net worth set to *${formatZAR(nw.current_value)}*\n` +
      `Yearly budget goal: ${formatZAR(nw.yearly_budget_goal)}\n` +
      `Every expense you log will now adjust this automatically.`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] setNetWorth error:", err?.response?.data ?? err?.message ?? err);
    await ctx.reply(`❌ Couldn't set net worth.\nError: ${err?.message ?? "unknown"}`);
  }
}

async function handleQueryNetWorth(ctx: Context) {
  try {
    const nw = await getNetWorth(userId);
    const bar = progressBar(nw.budget_progress_pct);
    await ctx.reply(
      `💎 *Net Worth*\n\n` +
      `Current: *${formatZAR(nw.current_value)}*\n` +
      `Base: ${formatZAR(nw.base_value)}\n\n` +
      `📊 *Yearly goal: ${formatZAR(nw.yearly_budget_goal)}*\n` +
      `${bar} ${nw.budget_progress_pct}%\n` +
      `Saved: ${formatZAR(nw.saved_this_year)} · Remaining: ${formatZAR(nw.budget_remaining)}`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    if (err?.response?.status === 404) {
      await ctx.reply("No net worth set yet.\nTry: *set net worth R50000*", { parse_mode: "Markdown" });
    } else {
      console.error("[HANDLER] getNetWorth error:", err?.message);
      await ctx.reply("❌ Couldn't fetch net worth.");
    }
  }
}

async function handleSignals(ctx: Context, parsed: ParsedMessage) {
  await ctx.reply("📡 Scanning forex pairs... (~10 seconds)");
  try {
    const signals = await getTradingSignal(parsed.symbol);
    const top = signals.slice(0, 5);
    const emoji: Record<string, string> = { BUY: "🟢", SELL: "🔴", HOLD: "🟡", ERROR: "⚪" };
    const lines = top.map((s: any) =>
      `${emoji[s.signal ?? s.recommendation] ?? "⚪"} *${s.symbol}* — ${s.signal ?? s.recommendation}\n` +
      `  Price: ${s.price ?? "N/A"} · RSI: ${s.rsi ?? "?"} · Score: ${s.score ?? 0}`
    );
    await ctx.reply(
      `📈 *Forex Signals*\n\n${lines.join("\n\n")}\n\n_RSI + MACD + EMA + Breakout + Pullback_`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] signals error:", err?.message);
    await ctx.reply("❌ Couldn't fetch signals. Is the Python API running?");
  }
}

async function handleSetGoal(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.goalTarget) {
    await ctx.reply("Need a target amount.\nTry: *save R10000 hard by December*", { parse_mode: "Markdown" });
    return;
  }
  try {
    const difficulty = parsed.goalDifficulty ?? "MEDIUM";
    const XP_MAP: Record<string, number> = { EASY: 50, MEDIUM: 150, HARD: 300 };
    const goal = await createGoal({
      userId, title: parsed.goalTitle ?? "New Goal",
      type: parsed.goalType ?? "CUSTOM", difficulty,
      targetValue: parsed.goalTarget, deadline: parsed.goalDeadline,
    });
    const xp = await awardXP(userId, "SET_GOAL");
    await ctx.reply(
      `🎯 Goal created!\n*${goal.title}*\n${DIFFICULTY_EMOJI[difficulty]} ${difficulty} · ${XP_MAP[difficulty]} XP on completion\n` +
      `Target: ${formatZAR(goal.target_value)}` +
      (goal.deadline ? `\nDeadline: ${new Date(goal.deadline).toLocaleDateString("en-ZA")}` : "") +
      `\n\n${buildXPMessage(xp)}` + (xp.leveledUp ? levelUpMsg(xp) : ""),
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] setGoal error:", err?.response?.data ?? err?.message ?? err);
    await ctx.reply(`❌ Couldn't create goal.\nError: ${err?.message ?? "unknown"}`);
  }
}

async function handleQueryGoals(ctx: Context) {
  try {
    const goals = await getGoals(userId, false);
    if (!goals.length) {
      await ctx.reply("No active goals yet.\nTry: *save R10000 hard by December*", { parse_mode: "Markdown" });
      return;
    }
    const lines = goals.map((g: any) =>
      `${DIFFICULTY_EMOJI[g.difficulty] ?? "🎯"} *${g.title}*\n` +
      `${progressBar(g.progress_pct)} ${g.progress_pct}%\n` +
      `${formatZAR(g.current_value)} / ${formatZAR(g.target_value)} · ${g.xp_reward} XP`
    );
    await ctx.reply(`Your goals:\n\n${lines.join("\n\n")}`, { parse_mode: "Markdown" });
  } catch (err: any) {
    console.error("[HANDLER] queryGoals error:", err?.message);
    await ctx.reply("❌ Couldn't fetch goals. Is the Python API running?");
  }
}

async function handleQuerySpending(ctx: Context) {
  try {
    const summary = await getSpendingSummary(userId);
    if (!summary.length) {
      await ctx.reply("No spending data yet.\nTry: *log R200 Pick n Pay*", { parse_mode: "Markdown" });
      return;
    }
    const total = summary.reduce((s: number, r: any) => s + r.total, 0);
    const lines = summary.slice(0, 6).map((r: any) => `  ${r.category}: ${formatZAR(r.total)}`);
    await ctx.reply(`📊 This month:\n\n${lines.join("\n")}\n\n*Total: ${formatZAR(total)}*`, { parse_mode: "Markdown" });
  } catch (err: any) {
    console.error("[HANDLER] querySpending error:", err?.message);
    await ctx.reply("❌ Couldn't fetch spending. Is the Python API running?");
  }
}

async function handleDailyComplete(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.dailyGoalKey) {
    await ctx.reply("Which goal?\nTry: *done gym* · *done code* · *done maths* · *done reading*");
    return;
  }
  try {
    const result = await completeDailyGoal(userId, parsed.dailyGoalKey);
    const bar = progressBar(result.progress?.progress_pct ?? 0);
    let msg = `${result.message}\n*${result.new_xp_total} XP* · Level *${result.new_level}* — ${result.level_title}`;
    if (result.leveled_up) msg += levelUpMsg({ newLevel: result.new_level, levelTitle: result.level_title });
    if (result.progress) msg += `\n\n${bar} ${result.progress.progress_pct}% to Level ${result.new_level + 1}`;
    await ctx.reply(msg, { parse_mode: "Markdown" });
  } catch (err: any) {
    if (err?.response?.status === 400) {
      await ctx.reply("Already done today! 👍");
    } else {
      console.error("[HANDLER] dailyComplete error:", err?.message);
      await ctx.reply("❌ Couldn't log that. Is the Python API running?");
    }
  }
}

async function handleDailyStatus(ctx: Context) {
  try {
    const status = await getDailyStatus(userId);
    const lines = status.goals.map((g: any) =>
      `${g.completed ? "✅" : "⬜"} ${g.title} (+${g.xp_gain} / -${g.xp_loss} XP)`
    );
    const done = status.goals.filter((g: any) => g.completed).length;
    const xpText = status.total_xp_today >= 0 ? `+${status.total_xp_today}` : `${status.total_xp_today}`;
    await ctx.reply(
      `📅 *Today's goals* (${done}/${status.goals.length} done)\n\n` +
      `${lines.join("\n")}\n\nXP today: *${xpText}*`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] dailyStatus error:", err?.message);
    await ctx.reply("❌ Couldn't fetch daily goals. Is the Python API running?");
  }
}

async function handleClaimGoalXp(ctx: Context, parsed: ParsedMessage) {
  const title = (parsed.goalName || "").trim();
  try {
    const result = await completeGoalByTitle(userId, title || "latest");
    await ctx.reply(
      `✅ Goal claimed!\n*${result.title}*\n+${result.xp_reward} XP\n\nYou are now at level *${result.new_level}*.`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] claimGoalXp error:", err?.message);
    await ctx.reply(
      `❌ I couldn't find an active goal to claim XP for.\nTry: *goal achieved* or *claim xp <goal name>*`,
      { parse_mode: "Markdown" }
    );
  }
}

// ── Todos ─────────────────────────────────────────────────────────────────────

async function handleAddTodo(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.todoContent) {
    await ctx.reply("What's the todo?\nTry: *todo: finish report*", { parse_mode: "Markdown" });
    return;
  }
  try {
    await createTodo(userId, parsed.todoContent);
    await ctx.reply(
      `✅ Todo added: "${parsed.todoContent}"\n\n` +
      `⏰ Reminders at +10h, +15h, +22h\n` +
      `🗑️ Auto-deletes after 24h`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] addTodo error:", err?.message);
    await ctx.reply("❌ Couldn't save that todo.");
  }
}

async function handleQueryTodos(ctx: Context) {
  try {
    const todos = await getTodos(userId, false);
    if (!todos.length) {
      await ctx.reply("No active todos.\nTry: *todo: finish report*", { parse_mode: "Markdown" });
      return;
    }
    const lines = todos.map((t: any, i: number) => {
      const hrs = hoursElapsed(new Date(t.createdAt));
      const hoursLeft = Math.max(0, Math.round(24 - hrs));
      return `${i + 1}. ${t.content}\n   ⏳ ${hoursLeft}h left`;
    });
    await ctx.reply(
      `📋 *Your todos*\n\n${lines.join("\n\n")}\n\n_Mark done with: done todo 1_`,
      { parse_mode: "Markdown" }
    );
  } catch (err: any) {
    console.error("[HANDLER] queryTodos error:", err?.message);
    await ctx.reply("❌ Couldn't fetch todos.");
  }
}

async function handleDoneTodo(ctx: Context, parsed: ParsedMessage) {
  if (!parsed.todoIndex) {
    await ctx.reply("Which todo number?\nTry: *done todo 1*", { parse_mode: "Markdown" });
    return;
  }
  try {
    const todos = await getTodos(userId, false);
    const target = todos[parsed.todoIndex - 1];
    if (!target) {
      await ctx.reply(`No todo #${parsed.todoIndex}. You have ${todos.length} active todos.`);
      return;
    }
    await completeTodo(target.id);
    await ctx.reply(`✅ Done: "${target.content}"`, { parse_mode: "Markdown" });
  } catch (err: any) {
    console.error("[HANDLER] doneTodo error:", err?.message);
    await ctx.reply("❌ Couldn't complete that todo.");
  }
}

// ── Businesses ────────────────────────────────────────────────────────────────

async function handleQueryBusinesses(ctx: Context) {
  try {
    const businesses = await getBusinesses(userId);
    if (!businesses.length) {
      await ctx.reply("No businesses yet. Add them on the dashboard.");
      return;
    }
    const lines = businesses.map((b) => {
      const amount = b.monthly_amount.toLocaleString("en-ZA", { maximumFractionDigits: 2 });
      return `${b.name}\nR${amount} · ${b.employee || "Unassigned"}`;
    });
    // Plain text: names containing _ or * would break Telegram Markdown
    await ctx.reply(lines.join("\n\n"));
  } catch (err: any) {
    console.error("[HANDLER] queryBusinesses error:", err?.message);
    await ctx.reply("❌ Couldn't fetch businesses. Is the Python API running?");
  }
}

// ── Help ──────────────────────────────────────────────────────────────────────

async function handleHelp(ctx: Context) {
  await ctx.reply(
    `*MonoxBot Commands*\n\n` +
    `💰 *Expenses*\n` +
    `  log R250 Woolworths\n` +
    `  spent R150 Uber\n\n` +
    `💵 *Income*\n` +
    `  income R5000 salary\n\n` +
    `💎 *Net Worth*\n` +
    `  set net worth R50000\n` +
    `  net worth\n\n` +
    `🎯 *Goals*\n` +
    `  save R1000 easy\n` +
    `  save R10000 hard by December\n` +
    `  show goals\n\n` +
    `📅 *Daily Goals*\n` +
    `  daily\n` +
    `  done gym · done code · done meditation · done reading\n\n` +
    `🏢 *Businesses*\n` +
    `  businesses\n\n` +
    `📝 *Notes*\n` +
    `  notes → 1 add or 2 view → pick notebook\n` +
    `  note: buy milk → saves to General instantly\n\n` +
    `📋 *Todos* (auto-deleted after 24h)\n` +
    `  todo: finish report\n` +
    `  todos\n` +
    `  done todo 1\n\n` +
    `📈 *Trading*\n` +
    `  signals\n` +
    `  check EURUSD\n\n` +
    `📊 *Stats*\n` +
    `  spending · budget`,
    { parse_mode: "Markdown" }
  );
}