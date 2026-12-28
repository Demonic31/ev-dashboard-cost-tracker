// Calcul commun des offres (web/static/offers.js) : valeurs attendues calculées à la main.
// Lancement : node --test tests/js/offers.test.js
process.env.TZ = "Europe/Paris";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const root = path.join(__dirname, "..", "..");
const Offers = require(path.join(root, "web", "static", "offers.js"));

const PRICES = { "heures-creuses": { hc: 0.1, hp: 0.2 }, "zen-week-end": { low: 0.1, high: 0.3 }, base: { all: 0.25 },
                 "zen-flex": { eco_hc: 0.1, eco_hp: 0.2, sob_hc: 0.3, sob_hp: 0.7 },
                 "octopus-go": { hc: 0.1, hp: 0.2 }, "gdb-novafixe": { hc: 0.1, hp: 0.2 },
                 octosaisons: { rouge_hp: 0.9, ete_hc: 0.1, ete_hp: 0.2, hiver_hc: 0.3, hiver_hp: 0.4 },
                 "te-charge-heures": { hsc: 0.1, hc: 0.2, hp: 0.4 }, "te-heures-eco-plus": { hc: 0.1, hp: 0.2, vigilance: 0.7 } };
const provided = Object.fromEntries(["edf", "gaz-de-bordeaux", "octopus", "totalenergies"].flatMap(p => require(path.join(root, "tariffs", p, "offers.json")).offers).filter(o => o.rules).map(o =>
  [o.id, { ...o, prices: Object.fromEntries(Object.entries(PRICES[o.id]).map(([k, price]) => [k, [{ since: null, price }]])) }]));
const CTX = { meterHours: [22, 6], colors: [], calendars: {}, format: v => v.toFixed(2).replace(".", ",") };
const charge = (start, end, kwh = 10, offPeakShare = 1) => ({ start, end, kwh, offPeakShare });
const cost = (id, c, ctx = {}) => Offers.compute(provided[id], [].concat(c), { ...CTX, ...ctx }).cost;
const near = (got, want) => assert.ok(Math.abs(got - want) < 1e-9, `${got} au lieu de ${want}`);

test("Base : un seul prix, avec ou sans heure de fin", () => {
  near(cost("base", charge("2026-11-03T20:00:00", "2026-11-04T02:00:00")), 2.5);
  near(cost("base", charge("2026-11-03T20:00:00", "", 10, 0.4)), 2.5);
});

test("Heures creuses : plages d'hiver et d'été", () => {
  near(cost("heures-creuses", charge("2026-11-03T22:00:00", "2026-11-04T00:00:00")), 1.5);   // hiver : HC dès 23h
  near(cost("heures-creuses", charge("2026-07-01T00:00:00", "2026-07-01T02:00:00")), 1.5);   // été : HC dès 1h
  near(cost("heures-creuses", charge("2026-07-01T12:00:00", "2026-07-01T14:00:00")), 1.5);   // été : HC 13h–16h
  near(cost("heures-creuses", charge("2027-01-15T12:00:00", "2027-01-15T14:00:00")), 2);     // rien l'après-midi en hiver
});

test("Heures creuses : le changement de saison s'applique à minuit", () => {
  // 31 octobre 23h → 1er novembre 1h : première heure en HP (été), seconde en HC (hiver)
  near(cost("heures-creuses", charge("2026-10-31T23:00:00", "2026-11-01T01:00:00")), 1.5);
});

test("Zen Week-End : semaine, week-end, férié et passage de l'un à l'autre", () => {
  near(cost("zen-week-end", charge("2026-11-04T10:00:00", "2026-11-04T12:00:00")), 3);       // mercredi, HP
  near(cost("zen-week-end", charge("2026-11-07T10:00:00", "2026-11-07T12:00:00")), 1);       // samedi
  near(cost("zen-week-end", charge("2026-11-11T10:00:00", "2026-11-11T12:00:00")), 1);       // férié
  near(cost("zen-week-end", charge("2026-11-04T21:00:00", "2026-11-04T23:00:00")), 2);       // moitié HP, moitié HC
  near(cost("zen-week-end", charge("2026-11-08T23:00:00", "2026-11-09T07:00:00")), 10 * (7 * 0.1 + 0.3) / 8);  // dimanche → lundi 7h
});

test("Zen Week-End : heures creuses du compteur", () => {
  near(cost("zen-week-end", charge("2026-11-04T10:00:00", "2026-11-04T12:00:00"), { meterHours: [11, 19] }), 2);
});

test("Zen Flex : jour Sobriété connu, impossible, approché par Tempo", () => {
  const day = c => ({ calendars: { zen_flex: c } }), tue = charge("2026-11-03T09:00:00", "2026-11-03T11:00:00");
  near(cost("zen-flex", tue, day({ "2026-11-03": "sobriete" })), 7);
  near(cost("zen-flex", tue, day({ "2026-11-03": "bonus" })), 2);
  const red = { colors: [{ day: "2026-11-03", color: "ROUGE" }, { day: "2026-07-01", color: "ROUGE" }] };
  near(cost("zen-flex", tue, red), 7);
  assert.equal(Offers.compute(provided["zen-flex"], [tue], { ...CTX, ...red }).guessed, 1);
  near(cost("zen-flex", charge("2026-07-01T09:00:00", "2026-07-01T11:00:00"), red), 2);      // hors saison
  near(cost("zen-flex", charge("2026-11-07T09:00:00", "2026-11-07T11:00:00"), day({ "2026-11-07": "sobriete" })), 2);  // samedi
});

test("Sans heure de fin : jour de début et part en heures creuses de la recharge", () => {
  near(cost("heures-creuses", charge("2026-11-03T22:00:00", "", 10, 0.75)), 1.25);
  near(cost("zen-week-end", charge("2026-11-04T22:00:00", "", 10, 0.75)), 1.5);
  near(cost("zen-week-end", charge("2026-11-07T22:00:00", "", 10, 0.75)), 1);
  near(cost("zen-flex", charge("2026-11-03T22:00:00", "", 10, 0.5), { calendars: { zen_flex: { "2026-11-03": "sobriete" } } }), 5);
});

test("Changements d'heure : la durée réelle compte", () => {
  // 29 mars 2026 : 1h → 4h dure 2 h, dimanche entier au prix bas ; HC d'hiver jusqu'au 31 mars
  near(cost("heures-creuses", charge("2026-03-29T01:00:00", "2026-03-29T08:00:00")), 10 * (5 * 0.1 + 0.2) / 6);
  // 25 octobre 2026 : 0h → 4h dure 5 h, HC d'été dès 1h (4 h, dont 2h–3h deux fois)
  near(cost("heures-creuses", charge("2026-10-25T00:00:00", "2026-10-25T04:00:00")), 10 * (4 * 0.1 + 0.2) / 5);
});

test("Prix datés : celui en vigueur au début de chaque recharge", () => {
  const offer = { ...provided.base, prices: { all: [{ since: "2026-02-01", price: 0.2 }, { since: "2026-08-01", price: 0.3 }] } };
  const at = day => Offers.compute(offer, [charge(day + "T10:00:00", day + "T11:00:00")], CTX).cost;
  near(at("2026-01-15"), 2);
  near(at("2026-07-31"), 2);
  near(at("2026-08-01"), 3);
  assert.equal(Offers.detail(offer, CTX, "2026-07-31", null), "0,20 €/kWh");
  assert.equal(Offers.sinceAt(offer, "2026-07-31"), "2026-02-01");
  const before = day => Offers.compute(offer, [charge(day + "T10:00:00", day + "T11:00:00")], CTX).before;
  assert.deepEqual([before("2026-01-31"), before("2026-02-01")], [1, 0]);
  assert.equal(Offers.sinceAt(provided.base, "2026-07-31"), "");  // prix du .env : sans date
});

test("Jours fériés mobiles", () => {
  for (const day of ["2026-04-06", "2026-05-14", "2026-05-25", "2027-03-29"]) assert.ok(Offers.isHoliday(new Date(day + "T12:00:00")), day);
  assert.ok(!Offers.isHoliday(new Date("2026-04-05T12:00:00")));
});

test("Textes : prix, plages et répartition", () => {
  const offer = provided["heures-creuses"], charges = [charge("2026-11-03T22:00:00", "2026-11-04T00:00:00")];
  assert.deepEqual(Offers.detail(offer, CTX, "2026-11-30", Offers.compute(offer, charges, CTX)).split("\n").slice(0, 3),
    ["☀️ avr.–oct. HP 0,20 · HC 1h–6h et 13h–16h 0,10 €/kWh", "❄️ nov.–mars HP 0,20 · HC 23h–7h 0,10 €/kWh",
     "50 % en heures creuses sur la période"]);
  assert.equal(Offers.detail(offer, CTX, "2026-11-30", Offers.compute(offer, [], CTX)).split("\n").length, 3);
});

test("Charge'Heures : super creuses, creuses et pleines, heures du compteur ignorées", () => {
  near(cost("te-charge-heures", charge("2026-11-03T22:00:00", "2026-11-04T08:00:00")), 4 * 0.1 + 4 * 0.2 + 2 * 0.4);
  near(cost("te-charge-heures", charge("2026-11-04T02:00:00", "2026-11-04T06:00:00")), 1);
  near(cost("te-charge-heures", charge("2026-11-04T06:00:00", "2026-11-04T07:00:00"), { meterHours: [12, 20] }), 2);
});

test("Heures Eco+ : vigilance les jours Éclair, samedi compris, jour non publié approché par Tempo", () => {
  const morning = charge("2026-12-22T06:00:00", "2026-12-22T11:00:00"), day = c => ({ calendars: { te_eclair: c } });
  near(cost("te-heures-eco-plus", morning, day({ "2026-12-22": "eclair" })), 10 * (2 * 0.2 + 3 * 0.7) / 5);
  near(cost("te-heures-eco-plus", morning, day({ "2026-12-22": "normal" })), 2);
  near(cost("te-heures-eco-plus", morning, { colors: [{ day: "2026-12-22", color: "ROUGE" }] }), 5);
  near(cost("te-heures-eco-plus", charge("2026-12-19T07:00:00", "2026-12-19T10:00:00"), day({ "2026-12-19": "eclair" })), 7);
  near(cost("te-heures-eco-plus", charge("2026-12-21T22:00:00", "2026-12-22T06:00:00"), day({ "2026-12-22": "eclair" })), 1);  // la nuit : HC
});

test("OctoSaisons : été, hiver et jours rouges de Tempo, sans jour approché", () => {
  const tempo = { calendars: { tempo: { "2026-12-22": "ROUGE", "2026-12-23": "BLANC" } } };
  near(cost("octosaisons", charge("2026-07-01T09:00:00", "2026-07-01T13:00:00")), 1.5);          // été : HP puis HC dès 11h
  near(cost("octosaisons", charge("2026-10-31T22:00:00", "2026-11-01T02:00:00")), 2);            // le tarif d'hiver commence à minuit
  near(cost("octosaisons", charge("2026-12-22T05:00:00", "2026-12-22T09:00:00"), tempo), 6);     // rouge : HC jusqu'à 7h
  near(cost("octosaisons", charge("2026-12-22T19:00:00", "2026-12-22T23:00:00"), tempo), 6);     // rouge : HC dès 21h
  near(cost("octosaisons", charge("2026-12-23T09:00:00", "2026-12-23T13:00:00"), tempo), 4);     // blanc : hiver, plus de HC à 11h
  assert.equal(Offers.compute(provided.octosaisons, [charge("2026-12-24T09:00:00", "2026-12-24T13:00:00")], CTX).guessed, 0);
});

test("Octopus Go et NovaFixe : mêmes plages que Heures creuses", () => {
  for (const c of [charge("2026-11-03T22:00:00", "2026-11-04T08:00:00"), charge("2026-07-01T00:00:00", "2026-07-01T14:00:00")])
    for (const id of ["octopus-go", "gdb-novafixe"]) near(cost(id, c), cost("heures-creuses", c));
});
