# DiscFoundry Themes

DiscFoundry themes are YAML files containing a theme identity, a map of CSS color variables, and optional font stacks. Built-in themes and user-imported themes use the same format.

## Built-In Themes

Built-in theme files are stored in `src/discfoundry/themes/` and include:

- ValenForge Dark and Light
- Catppuccin Dark and Light
- Dracula Dark and Light
- Tokyo Night and Day
- Nord Dark and Light
- Gruvbox Dark and Light

Built-in themes use Inter and Orbitron by default. Catppuccin and Nord use IBM Plex Sans, Dracula uses Inter for body text and Fira Code for headings, Gruvbox uses IBM Plex Sans for body text and Fira Code for headings, and Tokyo Night and Tokyo Day use Inter for body text and JetBrains Mono for headings.

User themes are loaded from:

```text
<data_dir>/themes/
```

The default data directory is `~/discfoundry/themes/`. The exact data directory can be changed with `DISCFOUNDRY_DATA_DIR`.

## Minimal Theme

Only `id`, `name`, and a non-empty `colors` map are required by the importer. `fonts` is optional; when present, it must be a non-empty map of string names to CSS font-family values.

```yaml
id: my-theme-dark
name: My Theme (Dark)
colors:
  bg: "#202020"
  text: "#F0F0F0"
  accent: "#66CCFF"
fonts:
  body: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
  heading: "'Orbitron', sans-serif"
```

For a complete result, define all supported tokens listed below. Missing tokens fall back to the base stylesheet, so incomplete themes may look partially like ValenForge.

## Theme Families

Add `family` and `mode` when creating light and dark variants:

```yaml
id: my-theme-dark
name: My Theme (Dark)
family: my-theme
mode: dark
description: Optional description shown only in the YAML source.
fonts:
  body: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
  heading: "'Orbitron', sans-serif"
colors:
  # ...
```

```yaml
id: my-theme-light
name: My Theme (Light)
family: my-theme
mode: light
colors:
  # ...
```

The top-bar theme button finds the theme with the same `family` and the opposite `mode`. If those fields are omitted, the family is inferred by removing a trailing `-dark` or `-light` from the ID, and the mode is inferred from the ID suffix.

Use a unique ID. IDs should be lowercase, stable, and use hyphens, for example `solarized-dark`.

## Supported Tokens

Each key below becomes a CSS custom property with the same name, prefixed by `--`. For example, `bg-card` becomes `var(--bg-card)`.

### Core Palette

| Token | Purpose |
| --- | --- |
| `bg` | Page background |
| `bg-card` | Card and panel background |
| `bg-card-hover` | Hovered card, button, or navigation background |
| `border` | Standard borders and dividers |
| `text` | Primary text |
| `text-dim` | Secondary and muted text |
| `accent` | Primary accent and active controls |
| `accent-hover` | Hover accent and highlighted labels |
| `green` | Success state |
| `yellow` | Attention state and theme toggle |
| `red` | Error and destructive state |
| `orange` | Progress and warm accent color |
| `orange-glow` | Warm accent text and warnings |
| `silver` | Headings and emphasized neutral text |
| `shadow` | Card shadow value |

### Layout and Controls

| Token | Purpose |
| --- | --- |
| `body-background` | Complete CSS background value for the page |
| `grid-color` | Decorative background grid color |
| `nav-background` | Top navigation background |
| `nav-shadow` | Top navigation shadow value |
| `card-background` | Card gradient or background value |
| `button-background` | Standard button and toast background |
| `button-border-hover` | Standard button hover border |
| `primary-end` | End color of primary button gradients |
| `primary-text` | Text color on primary buttons |
| `primary-shadow` | Primary button and slider shadow color |
| `input-background` | Textarea and dark input background |
| `progress-background` | Empty progress track |
| `table-hover` | Table row hover background |
| `title-hover` | Title row hover background |
| `focus-ring` | Focus outline shadow color |

### Buttons and Statuses

| Token | Purpose |
| --- | --- |
| `danger-background` | Destructive button background |
| `danger-text` | Destructive button text |
| `explain-background` | Explanation/warm button background |
| `explain-border` | Explanation/warm button border |
| `explain-hover-background` | Explanation/warm button hover background |
| `success-border` | Assistant success/status border |
| `badge-idle-background` | Idle and pending badge background |
| `badge-idle-text` | Idle and pending badge text |
| `badge-scanning-background` | Scanning badge background |
| `badge-scanning-text` | Scanning badge text |
| `badge-ripping-background` | Ripping and ejecting badge background |
| `badge-verified-background` | Verified and published badge background |
| `badge-verified-text` | Verified and published badge text |
| `badge-failed-text` | Failed badge text |
| `badge-offline-background` | Offline badge background |
| `badge-offline-text` | Offline badge text |
| `badge-ejecting-text` | Ejecting badge text |

### Modals, Assistant, and Logs

| Token | Purpose |
| --- | --- |
| `modal-backdrop` | Modal and dialog backdrop |
| `modal-background` | Modal and dialog background |
| `modal-shadow` | Modal and tooltip shadow value |
| `assistant-user-background` | Assistant user message background |
| `assistant-user-border` | Assistant user message border |
| `assistant-user-text` | Assistant user message text |
| `assistant-bot-background` | Assistant bot message background |
| `tooltip-background` | Tooltip background |
| `tooltip-border` | Tooltip border |
| `tooltip-text` | Tooltip text |
| `log-background` | Log viewer background |
| `log-text` | Log viewer text |

### Settings Controls

| Token | Purpose |
| --- | --- |
| `active-background` | Active navigation and selected control background |
| `active-border` | Active navigation and selected control border |
| `notification-background` | Notification section background |
| `notification-disabled-background` | Disabled notification section background |
| `notification-disabled-border` | Disabled notification section border |
| `notification-disabled-text` | Disabled notification text |
| `switch-disabled-background` | Disabled switch background |
| `switch-disabled-border` | Disabled switch border |
| `switch-checked-disabled-background` | Checked disabled switch background |
| `switch-checked-disabled-border` | Checked disabled switch border |
| `switch-disabled-thumb` | Disabled switch thumb |
| `slider-fill` | Filled range slider track |
| `slider-track` | Unfilled range slider track |
| `slider-border` | Range slider border |
| `slider-thumb` | Range slider thumb |

## Complete Example

This is a small but complete family example. The color values are illustrative.

```yaml
id: example-dark
name: Example (Dark)
family: example
mode: dark
fonts:
  body: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
  heading: "'Orbitron', sans-serif"
colors:
  bg: "#20242A"
  bg-card: "#2A3038"
  bg-card-hover: "#343C47"
  border: "#46515F"
  text: "#E7ECF2"
  text-dim: "#AAB5C2"
  accent: "#5CC8FF"
  accent-hover: "#9BE1FF"
  green: "#8FD694"
  yellow: "#F2D47A"
  red: "#F27B82"
  orange: "#E99A61"
  orange-glow: "#F2D47A"
  silver: "#CBD5E1"
  shadow: "0 18px 50px rgba(0, 0, 0, .35)"
  body-background: "var(--bg)"
  grid-color: "rgba(92, 200, 255, .08)"
  nav-background: "rgba(32, 36, 42, .92)"
  nav-shadow: "0 8px 30px rgba(0, 0, 0, .25)"
  card-background: "linear-gradient(145deg, #2A3038, #20242A)"
  button-background: "#2A3038"
  button-border-hover: "#718096"
  primary-end: "#3987B0"
  primary-text: "#FFFFFF"
  primary-shadow: "rgba(92, 200, 255, .24)"
  danger-background: "#512B32"
  danger-text: "#F7B0B5"
  explain-background: "#503727"
  explain-border: "#E99A61"
  explain-hover-background: "#684A34"
  table-hover: "rgba(92, 200, 255, .08)"
  progress-background: "#171A1F"
  modal-backdrop: "rgba(0, 0, 0, .7)"
  modal-background: "linear-gradient(145deg, #2A3038, #20242A)"
  modal-shadow: "0 24px 80px rgba(0, 0, 0, .6)"
  input-background: "#171A1F"
  assistant-user-background: "rgba(92, 200, 255, .2)"
  assistant-user-border: "rgba(92, 200, 255, .45)"
  assistant-user-text: "#E7F8FF"
  assistant-bot-background: "#2A3038"
  active-background: "#343C47"
  active-border: "#718096"
  log-background: "#171A1F"
  log-text: "#E7ECF2"
  notification-background: "rgba(23, 26, 31, .65)"
  notification-disabled-background: "#343C47"
  notification-disabled-border: "#46515F"
  notification-disabled-text: "#AAB5C2"
  switch-disabled-background: "#343C47"
  switch-disabled-border: "#46515F"
  switch-checked-disabled-background: "#46515F"
  switch-checked-disabled-border: "#718096"
  switch-disabled-thumb: "#AAB5C2"
  badge-idle-background: "#343C47"
  badge-idle-text: "#CBD5E1"
  badge-scanning-background: "#25485B"
  badge-scanning-text: "#9BE1FF"
  badge-ripping-background: "#503727"
  badge-verified-background: "#2F4B34"
  badge-verified-text: "#8FD694"
  badge-failed-text: "#F27B82"
  badge-offline-background: "#373B3F"
  badge-offline-text: "#AAB5C2"
  badge-ejecting-text: "#E99A61"
  title-hover: "rgba(92, 200, 255, .08)"
  success-border: "rgba(143, 214, 148, .4)"
  focus-ring: "rgba(92, 200, 255, .2)"
  tooltip-background: "#343C47"
  tooltip-border: "#718096"
  tooltip-text: "#E7ECF2"
  slider-fill: "#5CC8FF"
  slider-track: "#343C47"
  slider-border: "#718096"
  slider-thumb: "#9BE1FF"
```

## Importing a Theme

1. Open **Settings**.
2. In the **Theme** field, click **Import YAML**.
3. Select a `.yaml` or `.yml` file.
4. DiscFoundry validates and stores the file in `<data_dir>/themes/`.
5. The imported theme is selected and previewed immediately.
6. Click **Save Changes** to make it the saved application theme.

The application does not need to restart. Imported themes are discovered dynamically. Refreshing the page also reloads the theme directory.

## Import Validation

The importer rejects files when:

- The extension is not `.yaml` or `.yml`.
- The filename contains a path component.
- The file is larger than 1 MB.
- The YAML root is not a mapping.
- `id` or `name` is missing or is not a string.
- `colors` is missing, empty, or contains non-string keys or values.
- `fonts` is present but is empty or contains non-string keys or values.
- Another built-in or imported theme already uses the same `id`.

YAML is parsed with `safe_load`; arbitrary Python objects and constructors are not supported.

## Preview and Save Behavior

Changing the selector or using the top-bar light/dark button on the Settings page only previews a theme. Leaving Settings and choosing **Discard** restores the previously saved theme.

The top-bar button on other pages immediately saves the selected variant. The button switches only between variants in the current family; it does not cycle through unrelated families.

## Troubleshooting

If a theme is not listed:

- Confirm the file is in `<data_dir>/themes/` or was imported through Settings.
- Confirm the extension is `.yaml` or `.yml`.
- Check the application log for YAML validation errors.
- Refresh the page after adding a file manually.
- Confirm the theme ID is not already in use.

If only some colors change, the theme is missing tokens. Add the complete token set from the example above. Any missing token uses the base stylesheet fallback. Font stacks use `fonts.body` and `fonts.heading`; omitted font entries use the built-in Inter and Orbitron fallbacks.
