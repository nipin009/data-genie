"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import * as Menu from "@radix-ui/react-dropdown-menu";
import { BarChart3, Database, MessageSquare, Moon, MoreHorizontal, PanelLeftClose, Pencil, Plus, Search, Sun, Trash2 } from "lucide-react";
import type { Conversation } from "../../lib/types";
import { deleteConversation, listConversations, renameConversation } from "../../lib/api";

function group(c: Conversation): string {
  const d = new Date(c.updated_at);
  const now = new Date();
  const days = Math.floor((new Date(now.toDateString()).getTime() - new Date(d.toDateString()).getTime()) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return "Previous 7 days";
  if (days < 30) return "Previous 30 days";
  return "Older";
}

export function Logo() {
  return (
    <span className="flex items-center gap-2">
      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-accent font-mono text-[12px] font-bold text-accent-ink">DG</span>
      <span className="text-[15px] font-semibold tracking-tight text-fg">Data Genie</span>
    </span>
  );
}

export function useTheme(): [boolean, () => void] {
  const [dark, setDark] = useState(true);
  useEffect(() => { setDark(document.documentElement.classList.contains("dark")); }, []);
  return [dark, () => {
    const next = !document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", next);
    localStorage.setItem("dg.theme", next ? "dark" : "light");
    setDark(next);
  }];
}

/** Left rail: new chat, searchable conversation history, and the app's pages. */
export default function Sidebar({ activeId, refreshKey = 0, onSelect, onNew, onClose }: {
  activeId?: string; refreshKey?: number; onSelect?: (id: string) => void; onNew?: () => void; onClose?: () => void;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [query, setQuery] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [dark, toggleTheme] = useTheme();

  async function load() {
    try { setConversations(await listConversations()); setError(null); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  useEffect(() => { void load(); }, [refreshKey]);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const out = new Map<string, Conversation[]>();
    for (const c of conversations) {
      if (q && !c.title.toLowerCase().includes(q)) continue;
      const g = group(c);
      out.set(g, [...(out.get(g) ?? []), c]);
    }
    return Array.from(out.entries());
  }, [conversations, query]);

  function open(id: string) {
    if (onSelect) onSelect(id);
    else router.push(`/?c=${encodeURIComponent(id)}`);
  }
  function newChat() {
    if (onNew) onNew();
    else router.push("/?new=1");
  }
  async function saveTitle(id: string) {
    const t = title.trim();
    setRenaming(null);
    if (!t) return;
    try { await renameConversation(id, t); await load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  async function remove(id: string) {
    if (!window.confirm("Delete this conversation? Its messages and feedback are removed.")) return;
    try {
      await deleteConversation(id);
      if (id === activeId) newChat();
      await load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  const nav = [
    { href: "/", label: "Chat", icon: MessageSquare },
    { href: "/analytics", label: "Analytics", icon: BarChart3 },
    { href: "/data", label: "Data", icon: Database },
  ];

  return (
    <nav className="flex h-full w-[264px] shrink-0 flex-col border-r border-line bg-surface-1/70">
      <div className="flex items-center justify-between px-3 pb-2 pt-3">
        <Link href="/" className="rounded-lg p-1"><Logo /></Link>
        {onClose && <button type="button" onClick={onClose} aria-label="Hide sidebar" className="rounded-lg p-1.5 text-fg-subtle hover:bg-surface-2 hover:text-fg"><PanelLeftClose size={16} /></button>}
      </div>
      <div className="px-3">
        <button type="button" onClick={newChat}
          className="flex h-9 w-full items-center gap-2 rounded-lg border border-line bg-surface-1 px-3 text-[13px] font-medium text-fg transition-colors hover:border-accent/50 hover:bg-accent/5">
          <Plus size={15} className="text-accent-fg" /> New question
        </button>
        <label className="mt-2 flex h-8 items-center gap-2 rounded-lg bg-surface-2/70 px-2.5 text-fg-subtle focus-within:text-fg">
          <Search size={13} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search chats"
            className="w-full bg-transparent text-[12.5px] text-fg outline-none placeholder:text-fg-subtle" />
        </label>
      </div>
      <div className="mt-2 min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {groups.map(([name, items]) => (
          <div key={name} className="mt-3">
            <p className="px-2 pb-1 font-mono text-[10.5px] uppercase tracking-wider text-fg-subtle">{name}</p>
            {items.map((c) => (
              <div key={c.conversation_id}
                className={`group flex items-center rounded-lg ${c.conversation_id === activeId ? "bg-surface-3 text-fg" : "text-fg-muted hover:bg-surface-2 hover:text-fg"}`}>
                {renaming === c.conversation_id ? (
                  <input autoFocus value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200}
                    onBlur={() => saveTitle(c.conversation_id)}
                    onKeyDown={(e) => { if (e.key === "Enter") void saveTitle(c.conversation_id); if (e.key === "Escape") setRenaming(null); }}
                    className="m-0.5 h-7 flex-1 rounded-md border border-accent/50 bg-surface-1 px-2 text-[13px] text-fg outline-none" />
                ) : (
                  <button type="button" onClick={() => open(c.conversation_id)} title={c.title}
                    className="min-w-0 flex-1 truncate px-2.5 py-1.5 text-left text-[13px]">{c.title}</button>
                )}
                <Menu.Root>
                  <Menu.Trigger aria-label="Conversation actions"
                    className="mr-1 rounded-md p-1 text-fg-subtle opacity-0 outline-none hover:bg-surface-3 hover:text-fg group-hover:opacity-100 data-[state=open]:opacity-100">
                    <MoreHorizontal size={14} />
                  </Menu.Trigger>
                  <Menu.Portal>
                    <Menu.Content align="start" sideOffset={4} className="z-50 min-w-36 rounded-lg border border-line-strong bg-surface-1 p-1 shadow-xl">
                      <Menu.Item onSelect={() => { setTitle(c.title); setRenaming(c.conversation_id); }}
                        className="flex cursor-default items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-fg outline-none data-[highlighted]:bg-surface-2"><Pencil size={13} /> Rename</Menu.Item>
                      <Menu.Item onSelect={() => void remove(c.conversation_id)}
                        className="flex cursor-default items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-bad outline-none data-[highlighted]:bg-bad/10"><Trash2 size={13} /> Delete</Menu.Item>
                    </Menu.Content>
                  </Menu.Portal>
                </Menu.Root>
              </div>
            ))}
          </div>
        ))}
        {!groups.length && !error && <p className="px-3 pt-4 text-[12px] text-fg-subtle">{query ? "No chats match." : "Your questions will appear here."}</p>}
        {error && <p className="px-3 pt-4 text-[12px] text-bad">{error}</p>}
      </div>
      <div className="border-t border-line p-2">
        {nav.map(({ href, label, icon: Icon }) => (
          <Link key={href} href={href}
            className={`flex h-8 items-center gap-2 rounded-lg px-2.5 text-[13px] ${pathname === href ? "bg-surface-3 text-fg" : "text-fg-muted hover:bg-surface-2 hover:text-fg"}`}>
            <Icon size={15} /> {label}
          </Link>
        ))}
        <button type="button" onClick={toggleTheme}
          className="flex h-8 w-full items-center gap-2 rounded-lg px-2.5 text-[13px] text-fg-muted hover:bg-surface-2 hover:text-fg">
          {dark ? <Sun size={15} /> : <Moon size={15} />} {dark ? "Light theme" : "Dark theme"}
        </button>
      </div>
    </nav>
  );
}
