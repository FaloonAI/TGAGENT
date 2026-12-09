# DESIGN.md — TGAGENT Next Admin Console

## 1. Aesthetic & Philosophy
- **Visual Language:** Dark-glass operational console inspired by the clean, modern glassmorphism of `remnashop.dev` (deep slate/obsidian canvas, subtle ambient radial glow, translucent frosted panels with hairline specular top borders, pill controls, and crisp status indicators).
- **Primary Priority:** Safety-critical clarity. Live vs. Offline connection state, pending approvals, active consents, and the emergency **Stop** control must remain scannable in under 2 seconds across all themes.
- **Extensibility:** Design tokens in `src/styles/tokens.css` are organized semantically (surface, glass, border, text, accent, status, radius, spacing, elevation) so future UI customization or theme editing only requires overriding token values without rewriting component CSS.
- **Iconography:** Standardize on `lucide-react` icons exclusively (no custom hand-drawn inline SVGs, no external icon fonts/CDNs).

## 2. Themes (`amoled`, `dark`, `light`)
The console supports three explicit themes via `<html data-theme="...">`:
- **`dark` (default):** Deep slate canvas (`#0c0e14`), translucent dark-glass surfaces, ambient cyan/indigo radial glow.
- **`amoled`:** True black canvas (`#000000`), ultra-dark elevated surfaces (`#07090d` / `#0d1017`) with crisp hairline borders for zero-bleed OLED displays.
- **`light`:** Soft cool-gray canvas (`#f3f5f9`), frosted white glass surfaces, and deepened cyan accent (`#0891b2`) to preserve WCAG AA contrast.
- **Accent & Density Customization:** `<html data-accent="teal|indigo|emerald|amber">` overrides `--accent-*` tokens safely, and `<html data-density="comfortable|compact">` adjusts panel/row padding. Only non-secret UI preferences (`tgagent.ui.*`) may be stored in `localStorage` on explicit user change; auth tokens and secrets never touch browser storage.

## 3. Color Tokens
| Role | `dark` | `amoled` | `light` | Usage |
|---|---|---|---|---|
| `--bg-canvas` | `#0c0e14` | `#000000` | `#f3f5f9` | App shell background |
| `--bg-surface` | `rgba(21, 25, 34, 0.78)` | `rgba(9, 11, 16, 0.92)` | `rgba(255, 255, 255, 0.84)` | Glass panels, topbar, sidebar |
| `--bg-elevated` | `rgba(32, 37, 49, 0.72)` | `rgba(17, 20, 28, 0.90)` | `rgba(241, 244, 249, 0.90)` | Cards, list rows, hover states |
| `--border-subtle` | `rgba(232, 236, 251, 0.09)` | `rgba(232, 236, 251, 0.11)` | `rgba(15, 23, 42, 0.09)` | 1px hairlines & dividers |
| `--border-strong` | `rgba(232, 236, 251, 0.18)` | `rgba(232, 236, 251, 0.22)` | `rgba(15, 23, 42, 0.18)` | Inputs, interactive controls |
| `--glass-highlight` | `rgba(255, 255, 255, 0.14)` | `rgba(255, 255, 255, 0.10)` | `rgba(255, 255, 255, 0.90)` | Top specular inset border |
| `--text-primary` | `#e8ecfb` | `#f5f7ff` | `#0f172a` | Headings, primary values |
| `--text-secondary` | `#8b93b8` | `#949ec2` | `#475569` | Labels, metadata, timestamps |
| `--accent-primary` | `#22d3ee` | `#22d3ee` | `#0891b2` | Primary CTAs, active rings |
| `--accent-foreground` | `#052024` | `#052024` | `#ffffff` | Text on primary accent fill |
| `--accent-soft` | `rgba(34, 211, 238, 0.14)` | `rgba(34, 211, 238, 0.16)` | `rgba(8, 145, 178, 0.12)` | Active nav pill & icon badges |
| `--status-live` | `#00c758` | `#00d964` | `#059669` | Connected / active / approved |
| `--status-warn` | `#f99c00` | `#ffaa1d` | `#d97706` | Pending / degraded / offline |
| `--status-danger` | `#fb2c36` | `#ff404a` | `#dc2626` | Emergency stop / denied / failed |

## 4. Typography & Numerals
- **UI Sans:** `'Inter', system-ui, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif` (local system stack; no external font CDNs under strict CSP `'self'`).
- **Monospace:** `'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace` for IDs, scopes, error codes, and timestamps.
- **Tabular Numerals:** `font-variant-numeric: tabular-nums` on all KPI counters, token budgets, and latency metrics.
- **KPI Labels:** `11px`, `font-weight: 600`, `text-transform: uppercase`, `letter-spacing: 0.04em`.

## 5. Layout, Radii & Motion
- **Full-Bleed Workspace Shell:** Edge-to-edge layout (`width: 100%; min-height: 100vh`) with a full-height sticky collapsible sidebar (`268px` expanded -> `80px` icon-only collapsed rail with `aria-expanded` toggle) on the left and a fluid right workspace (`topbar` + full-width `main-content`).
- **Split-Screen Auth Gate:** Unauthenticated view uses a full-viewport 2-column split layout pairing a security/trust hero column with a glassmorphic sign-in card featuring segmented `Bearer / Cookie+CSRF` tabs and an accessible secret visibility toggle.
- **Radii Scale:** `--radius-sm: 10px` (inputs, code blocks), `--radius-md: 14px` (list rows, chat bubbles), `--radius-lg: 20px` (panels, metric cards), `--radius-xl: 24px` (shell containers), `--radius-pill: 9999px` (buttons, badges, nav pills, theme/locale switches).
- **Glass & Ambient Background:** Static CSS radial gradients on `body` (no heavy canvas shaders) paired with `backdrop-filter: blur(20px) saturate(1.35)` on `.panel` / `.topbar` / `.sidebar`. Disabled gracefully when `prefers-reduced-motion` or non-backdrop environments apply.

## 6. Accessibility & Security Invariants
- **Keyboard & Screen Readers:** Visible `2px solid var(--accent-primary)` `:focus-visible` outlines, semantic landmarks (`<header>`, `<nav>`, `<main>`), `aria-live="polite"` for status announcements, `aria-label` on all icon/toggle controls, and `<button type="button">` semantics.
- **Security Rendering:** Strict plain-text rendering only (`React` text nodes, zero `dangerouslySetInnerHTML`); zero secrets in HTML, `localStorage`, or `sessionStorage` (bearer token lives in React memory only, or server-set `HttpOnly` cookie + `X-CSRF-Token`).
