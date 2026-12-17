// Static regressions for the Dec 14 2026 phone bugs.
const fs=require("fs"),assert=require("assert/strict");
const html=fs.readFileSync(__dirname+"/static/index.html","utf8");
// iOS focus auto-zoom: inputs must be >=16px, viewport must not lock scale
assert(/#lake-query \{[^}]*font-size:16px/.test(html),"search input 16px");
assert(/\.form-input \{[^}]*font-size: 16px/.test(html),"form inputs 16px");
assert(!/maximum-scale|user-scalable=no/.test(html),"viewport scale not locked");
// Default location: geolocation-first, no hard-coded Muskegon start
assert(!/43\.230|86\.300/.test(html),"no hard-coded Muskegon position");
assert(html.includes("awaitingLocation")&&html.includes("FALLBACK_VIEW"),"geo-first startup");
assert(html.includes("Location unavailable"),"fallback message present");
assert(html.includes("map.setView([userPos.lat, userPos.lon], 14)"),"first fix centers map");
// Version badge matches VERSION file
const version=fs.readFileSync(__dirname+"/VERSION","utf8").trim();
assert(html.includes("v"+version),"UI version badge matches VERSION "+version);
assert(html.includes("body.embedded #top-hud"),"embedded Awake/X padding");
assert(html.includes("btn-enable-compass")&&html.includes("enableCompass"),"explicit compass permission tap");
assert(!html.includes("addEventListener('touchstart')"),"no one-time touchstart permission trap");
assert(html.includes("rawHeading = null")&&html.includes("---°"),"no fake 000 heading");
assert(html.includes("btn-map-mode")&&html.includes("setBearing")&&html.includes("leaflet-rotate.js"),"heading-up mode");
assert(html.includes("zoomSnap: 0"),"smooth pinch zoom, no snap pop");
assert(html.includes("nextSheets"),"atomic survey sheet swap");
console.log("PASS: iOS 16px inputs, unlocked viewport, geolocation-first default, version badge "+version);
