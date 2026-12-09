# DESIGN.md — TGAGENT Next Admin Console

## 1. Aesthetic & Philosophy
- **Tone:** Restrained operational control console inspired by Linear and Vercel dashboards (`impeccable.style` discipline: zero decorative gradients, zero generic card-grid clutter, crisp typography, explicit operational state).
- **Primary Priority:** Safety-critical clarity. Live vs. Offline connection state, pending approvals, active consents, and the emergency **Stop** control must be scannable in under 2 seconds.
- **Themes:** Dark-first (`data-theme="dark"`) with an accessible high-contrast Light theme (`data-theme="light"`).

## 2. Color Tokens
| Role | Dark (`#0b0d10`) | Light (`#f7f8fa`) | Usage |
|---|---|---|---|
| `--bg-canvas` | `#0b0d10` | `#f7f8fa` | App shell background |
| `--bg-surface` | `#12151a` | `#ffffff` | Panels, tables, dialogs |
| `--bg-elevated` | `#181c23` | `#f1f3f6` | Hover states, subtle headers |
| `--border-subtle` | `#242933` | `#e2e5eb` | 1px hairlines & dividers |
| `--border-strong` | `#343b49` | `#c5ccd6` | Inputs, focusable containers |
| `--text-primary` | `#f1f4f8` | `#11161d` | Headings, primary values |
| `--text-secondary` | `#9aa4b2` | `#525d6c` | Labels, metadata, timestamps |
| `--accent-primary` | `#3b82f6` | `#2563eb` | Primary actions, active nav |
| `--status-live` | `#10b981` | `#059669` | Connected / active / approved |
| `--status-warn` | `#f59e0b` | `#d97706` | Pending / unknown effect / offline |
| `--status-danger` | `#ef4444` | `#dc2626` | Emergency stop / denied / failed |

## 3. Typography & Numerals
- **UI Sans:** `'IBM Plex Sans', 'Inter', system-ui, -apple-system, sans-serif`
- **Monospace:** `'JetBrains Mono', ui-monospace, SFMono-Regular, monospace` for IDs, scopes, error codes, and timestamps.
- **Tabular Numerals:** `font-variant-numeric: tabular-nums` on all token budgets, counts, and latency metrics.

## 4. Layout & Accessibility Rules
- **Shell:** Left navigation rail (`240px` desktop, collapsible drawer on mobile) + sticky top status bar (`Live/Offline` badge, locale toggle `RU / EN`, theme toggle, emergency `Stop` action) + fluid content workspace (`max-width: 1120px`).
- **Keyboard & Screen Readers:** Visible `2px solid var(--accent-primary)` `:focus-visible` outlines, semantic landmarks (`<header>`, `<nav>`, `<main>`), `aria-live="polite"` for status announcements, `aria-label` on all icon/toggle controls, proper `<button type="button">` semantics.
- **Security Rendering:** Strict plain-text rendering only (`React` text nodes, zero `dangerouslySetInnerHTML`); zero secrets in HTML, `localStorage`, or `sessionStorage` (bearer token lives in React memory only, or server-set `HttpOnly` cookie + `X-CSRF-Token`).
