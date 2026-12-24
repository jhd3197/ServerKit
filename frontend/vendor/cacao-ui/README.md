# Cacao UI

React 18 display components with optional CSS. The package has no mount, global
styles, theme manager, server or WebSocket. Import Badge, Stat and Meter from
`@cacao/ui`. Supply your own classes and slots or explicitly import
`@cacao/ui/styles.css` and override the variables in `@cacao/ui/tokens` in a
local theme scope. Import Icon from `@cacao/ui/icons` with a trusted map of
local glyphs. Hosts own value formatting, action handlers and accessibility labels.

Run `npm ci`, `npm test` and `npm run workbench` in this directory. Open
`workbench/index.html` to exercise the two independent themes. Run `npm pack`
for a portable snapshot. Keep React as a peer. Verify the archive in each
consumer before adoption. This private development package is not published.
