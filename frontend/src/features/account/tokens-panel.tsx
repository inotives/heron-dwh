"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, Search } from "lucide-react";
import { useMemo, useState } from "react";

import { api, unwrap } from "@/shared/api/client";
import { ErrorReference } from "@/shared/components/error-reference";

import { type Token, type TokenStatus, daysLeft, tokenStatus } from "./token-status";
import { fieldClass, formatDate, hintClass, inputClass, panelClass, primaryButtonClass } from "./ui";

const TOKENS_KEY = ["auth", "tokens"] as const;

type Filter = "all" | TokenStatus;

const FILTERS: ReadonlyArray<[Filter, string]> = [
  ["all", "All"],
  ["active", "Active"],
  ["expiring", "Expiring soon"],
  ["never", "Never expires"],
  ["expired", "Expired"],
  ["revoked", "Revoked"],
];

const STATUS_STYLE: Record<TokenStatus, { dot: string; text: string }> = {
  active: { dot: "bg-signal", text: "text-signal" },
  expiring: { dot: "bg-warning", text: "text-warning" },
  never: { dot: "bg-accent-foreground", text: "text-accent-foreground" },
  expired: { dot: "bg-muted-foreground", text: "text-muted-foreground" },
  revoked: { dot: "bg-destructive", text: "text-destructive" },
};

function statusLabel(token: Token, status: TokenStatus, now: number): string {
  switch (status) {
    case "active":
      return "Active";
    case "expiring": {
      const days = daysLeft(token.expires_at as string, now);
      return `Expires in ${days} ${days === 1 ? "day" : "days"}`;
    }
    case "never":
      return "Never expires";
    case "expired":
      return "Expired";
    case "revoked":
      return "Revoked";
  }
}

const EXPIRY_OPTIONS = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "180", label: "180 days" },
  { value: "365", label: "365 days" },
  { value: "never", label: "Never expire" },
] as const;

/** The user's own tokens: list with search and status filter, revoke, and create. */
export function TokensPanel() {
  const queryClient = useQueryClient();
  // One clock per render pass keeps every row's status consistent.
  const [now] = useState(() => Date.now());
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [confirming, setConfirming] = useState<string | null>(null);
  const [revokedIds, setRevokedIds] = useState<ReadonlySet<string>>(() => new Set());

  const tokens = useQuery({
    queryKey: TOKENS_KEY,
    queryFn: async () => unwrap(await api.GET("/api/v1/auth/tokens")),
  });

  const revoke = useMutation({
    mutationFn: async (id: string) =>
      unwrap(await api.DELETE("/api/v1/auth/tokens/{token_id}", { params: { path: { token_id: id } } })),
    onSuccess: (_data, id) => {
      setConfirming(null);
      setRevokedIds((ids) => new Set(ids).add(id));
      return queryClient.invalidateQueries({ queryKey: TOKENS_KEY });
    },
  });

  const rows = useMemo(
    () => (tokens.data ?? []).map((token) => ({ token, status: tokenStatus(token, now) })),
    [tokens.data, now],
  );
  const counts = useMemo(() => {
    const result: Record<Filter, number> = { all: rows.length, active: 0, expiring: 0, never: 0, expired: 0, revoked: 0 };
    for (const row of rows) {
      result[row.status] += 1;
    }
    return result;
  }, [rows]);
  const needle = query.trim().toLowerCase();
  const visible = rows.filter(
    ({ token, status }) =>
      (filter === "all" || status === filter) &&
      (!needle ||
        token.name.toLowerCase().includes(needle) ||
        `heron_pat_${token.token_prefix}`.includes(needle)),
  );

  return (
    <div className="flex flex-wrap items-start gap-5">
      <section aria-label="Your tokens" className={`${panelClass} min-w-0 flex-[2_1_600px] overflow-x-auto`}>
        <div className="flex flex-wrap items-center gap-2.5 border-b border-border px-3.5 py-3">
          <label className="flex h-8 flex-[1_1_220px] items-center gap-2 rounded-lg border border-input bg-background px-2.5 text-muted-foreground">
            <Search size={14} aria-hidden="true" />
            <input
              type="search"
              aria-label="Search tokens"
              placeholder="Search by name or prefix"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              className="min-w-0 flex-1 bg-transparent text-[13px] text-foreground outline-none"
            />
          </label>
          <div role="group" aria-label="Filter by status" className="flex flex-wrap gap-1.5">
            {FILTERS.map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={filter === value}
                onClick={() => setFilter(value)}
                className={[
                  "h-[30px] rounded-full border px-3 text-[13px]",
                  filter === value
                    ? "border-primary bg-accent text-accent-foreground"
                    : "border-input text-muted-foreground hover:text-foreground",
                ].join(" ")}
              >
                {label} <span className="tabular-nums">{counts[value]}</span>
              </button>
            ))}
          </div>
        </div>
        <table className="w-full border-separate border-spacing-0 text-[13px]">
          <thead>
            <tr className="text-xs text-muted-foreground">
              <th scope="col" className="border-b border-border px-3 py-2.5 text-left font-medium">Name</th>
              <th scope="col" className="border-b border-border px-3 py-2.5 text-left font-medium">Token</th>
              <th scope="col" className="border-b border-border px-3 py-2.5 text-left font-medium">Status</th>
              <th scope="col" className="border-b border-border px-3 py-2.5 text-right font-medium">Created</th>
              <th scope="col" className="border-b border-border px-3 py-2.5 text-right font-medium">Expires</th>
              <th scope="col" className="border-b border-border px-3 py-2.5 text-right font-medium">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {tokens.isPending ? (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-muted-foreground">Loading tokens…</td>
              </tr>
            ) : null}
            {tokens.isError ? (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-destructive">
                  Tokens could not be loaded. Reload the page.
                  <ErrorReference error={tokens.error} />
                </td>
              </tr>
            ) : null}
            {tokens.isSuccess && visible.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-muted-foreground">
                  {rows.length === 0 ? "No tokens yet. Create one to connect a script or an AI assistant." : "No tokens match."}
                </td>
              </tr>
            ) : null}
            {visible.map(({ token, status }) => (
              <tr key={token.id} data-testid="token-row" data-status={status}>
                <th scope="row" className="border-b border-border px-3 py-2.5 text-left font-medium">{token.name}</th>
                <td className="border-b border-border px-3 py-2.5 text-left font-mono text-xs text-muted-foreground">
                  heron_pat_{token.token_prefix}…
                </td>
                <td className="border-b border-border px-3 py-2.5 text-left">
                  <span className={`inline-flex items-center gap-1.5 ${STATUS_STYLE[status].text}`}>
                    <span aria-hidden="true" className={`size-2 rounded-full ${STATUS_STYLE[status].dot}`} />
                    {statusLabel(token, status, now)}
                  </span>
                </td>
                <td className="border-b border-border px-3 py-2.5 text-right tabular-nums">{formatDate(token.created_at)}</td>
                <td className="border-b border-border px-3 py-2.5 text-right tabular-nums">
                  {token.expires_at ? formatDate(token.expires_at) : "Never"}
                </td>
                <td className="border-b border-border px-3 py-2.5 text-right whitespace-nowrap">
                  {status === "revoked" || status === "expired" ? null : confirming === token.id ? (
                    <span className="inline-flex gap-1.5">
                      <button
                        type="button"
                        onClick={() => revoke.mutate(token.id)}
                        disabled={revoke.isPending}
                        aria-label={`Confirm revoke ${token.name}`}
                        className="h-7 rounded-md bg-destructive px-2.5 text-xs font-medium text-background"
                      >
                        Revoke
                      </button>
                      <button
                        type="button"
                        onClick={() => setConfirming(null)}
                        className="h-7 rounded-md px-2 text-xs text-muted-foreground hover:text-foreground"
                      >
                        Cancel
                      </button>
                    </span>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setConfirming(token.id)}
                      aria-label={`Revoke ${token.name}`}
                      className="h-7 rounded-md border border-[#4a2a33] px-2.5 text-xs text-[#f07a86] hover:bg-[#241a1f]"
                    >
                      Revoke
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {revoke.isError ? (
          <p role="alert" className="px-3.5 py-3 text-[13px] text-destructive">
            The token was not revoked. Try again.
            <ErrorReference error={revoke.error} />
          </p>
        ) : null}
      </section>
      <CreateToken
        revokedIds={revokedIds}
        onCreated={() => queryClient.invalidateQueries({ queryKey: TOKENS_KEY })}
      />
    </div>
  );
}

function CreateToken({
  revokedIds,
  onCreated,
}: Readonly<{ revokedIds: ReadonlySet<string>; onCreated: () => unknown }>) {
  const [name, setName] = useState("");
  const [expiry, setExpiry] = useState<(typeof EXPIRY_OPTIONS)[number]["value"]>("90");
  const [copied, setCopied] = useState(false);

  const create = useMutation({
    // Drop the plaintext token from the mutation cache as soon as the panel unmounts.
    gcTime: 0,
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/auth/tokens", {
          body: { name: name.trim(), expires_in_days: expiry === "never" ? null : Number(expiry) },
        }),
      ),
    onSuccess: () => {
      setName("");
      setCopied(false);
      return onCreated();
    },
  });
  // The plaintext token lives only in this component's memory and is shown once (D12).
  // Revoking that token from the list hides it too.
  const created = create.data && !revokedIds.has(create.data.id) ? create.data : undefined;

  return (
    <section aria-label="Create a token" className={`${panelClass} flex flex-[1_1_340px] flex-col gap-3 px-[18px] py-4 text-[13px]`}>
      <h2 className="text-[15px] font-semibold">Create a token</h2>
      <form
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          create.mutate();
        }}
      >
        <label className={fieldClass}>
          Name
          <input
            required
            maxLength={100}
            placeholder="What will use it?"
            value={name}
            onChange={(event) => setName(event.target.value)}
            className={inputClass}
          />
        </label>
        <label className={fieldClass}>
          Expires after
          <select
            value={expiry}
            onChange={(event) => setExpiry(event.target.value as typeof expiry)}
            className={inputClass}
          >
            {EXPIRY_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        {expiry === "never" ? (
          <p role="note" className="rounded-lg border border-[#5a4a20] bg-[#221e14] px-3 py-2 text-xs leading-normal text-warning">
            A token that never expires works until you revoke it. Prefer an expiry for scripts and agents.
          </p>
        ) : null}
        <button type="submit" disabled={create.isPending || !name.trim()} className={primaryButtonClass}>
          {create.isPending ? "Creating…" : "Create token"}
        </button>
        {create.isError ? (
          <p role="alert" className="text-destructive">
            The token was not created. Try again.
            <ErrorReference error={create.error} />
          </p>
        ) : null}
      </form>
      {created ? (
        <div
          role="status"
          aria-label="New token"
          data-testid="new-token"
          className="flex flex-col gap-2 rounded-[10px] border border-accent bg-[#1d1a26] px-3.5 py-3"
        >
          <span className="flex items-center gap-1.5 font-semibold text-signal">
            <Check size={16} aria-hidden="true" />
            Token &quot;{created.name}&quot; created
          </span>
          <span className="text-xs text-accent-foreground">Copy it now. It will not be shown again.</span>
          <code className="rounded-lg border border-input bg-background px-2.5 py-2 text-xs break-all text-signal">
            {created.token}
          </code>
          <button
            type="button"
            onClick={async () => {
              await navigator.clipboard.writeText(created.token);
              setCopied(true);
            }}
            className={`${primaryButtonClass} inline-flex items-center justify-center gap-2`}
          >
            <Copy size={14} aria-hidden="true" />
            {copied ? "Copied" : "Copy token"}
          </button>
          <span className={hintClass}>Use it as Authorization: Bearer in your MCP client.</span>
        </div>
      ) : null}
    </section>
  );
}
