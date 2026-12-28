// Calcul des offres d'électricité décrites dans tariffs/<fournisseur>/offers.json (format : tariffs/README.md).
// Aucune offre n'est connue ici : chaque instant d'une recharge prend le prix de la première règle qui lui correspond.
// Sans accès à la page, pour être testé avec Node (tests/js/offers.test.js).
const Offers = (() => {
  const STEP = 5 * 60e3;  // pas d'échantillonnage d'une recharge
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

  // Jours fériés français (fixes + lundi de Pâques, Ascension, lundi de Pentecôte)
  const holidays = {};
  function isHoliday(d) {
    const y = d.getFullYear();
    if (!holidays[y]) {
      // Dimanche de Pâques (algorithme de Meeus/Jones/Butcher)
      const a = y % 19, b = Math.floor(y / 100), c = y % 100, d4 = Math.floor(b / 4), e = b % 4;
      const f = Math.floor((b + 8) / 25), g = Math.floor((b - f + 1) / 3), h = (19 * a + b - d4 - g + 15) % 30;
      const i = Math.floor(c / 4), k = c % 4, l = (32 + 2 * e + 2 * i - h - k) % 7, m = Math.floor((a + 11 * h + 22 * l) / 451);
      const month = Math.floor((h + l - 7 * m + 114) / 31), day = (h + l - 7 * m + 114) % 31 + 1;
      const easter = n => iso(new Date(y, month - 1, day + n));
      holidays[y] = new Set([`${y}-01-01`, `${y}-05-01`, `${y}-05-08`, `${y}-07-14`, `${y}-08-15`, `${y}-11-01`, `${y}-11-11`, `${y}-12-25`,
                             easter(1), easter(39), easter(50)]);
    }
    return holidays[y].has(iso(d));
  }
  const isWeekend = d => d.getDay() % 6 === 0;
  const DAYS = { weekend: isWeekend, holiday: isHoliday };

  // Intervalle [a, b[, à cheval sur minuit (heures) ou sur la fin d'année (mois, jours MM-JJ) si a > b
  const inHours = (h, [a, b]) => a > b ? h >= a || h < b : h >= a && h < b;
  const inRange = (v, a, b) => a > b ? v >= a || v <= b : v >= a && v <= b;
  const hoursLabel = hours => hours.map(([a, b]) => `${a}h–${b % 24}h`).join(", ").replace(/, ([^,]*)$/, " et $1");
  // Plages d'une offre par nom ; « meter » : heures creuses du compteur (onglet Paramètres du Sheet)
  const hoursOf = (offer, name, ctx) => name === "meter" ? [ctx.meterHours.map(Number)] : offer.hours[name];

  // Jours particuliers d'une offre (Zen Flex : Sobriété) : calendrier lu par le serveur ; un jour possible mais
  // pas encore lu est approché par la couleur Tempo, et compté dans « guessed »
  function calendarOf(offer, ctx) {
    const c = offer.calendar, guessed = new Set();
    if (!c) return { guessed, has: () => false };
    const known = ctx.calendars?.[c.source] || {};
    const tempo = new Set((ctx.colors || []).filter(x => x.color === c.guess_tempo).map(x => x.day));
    return { guessed, has: d => {
      if (isNaN(d) || c.weekdays_only && (isWeekend(d) || isHoliday(d))) return false;
      const day = iso(d);
      if (c.from && !inRange(day.slice(5), c.from, c.to)) return false;
      if (day in known) return known[day] === c.type;
      if (c.guess_tempo) guessed.add(day);
      return tempo.has(day);
    } };
  }

  // Indice de la règle appliquée à un instant ; offPeak (true / false) remplace l'heure quand elle est inconnue
  function ruleAt(offer, d, calendar, ctx, offPeak = null) {
    return offer.rules.findIndex(r =>
      (!r.months || inRange(d.getMonth() + 1, ...r.months)) &&
      (!r.days || r.days.some(k => DAYS[k](d))) &&
      (!r.hours || (offPeak ?? hoursOf(offer, r.hours, ctx).some(h => inHours(d.getHours() + d.getMinutes() / 60, h)))) &&
      (!r.calendar || calendar.has(d)));
  }

  // Part de chaque règle dans une recharge {start, end, kwh, offPeakShare}, au prorata du temps de charge ;
  // sans heure de fin : jour de début, et part en heures creuses Tempo de la recharge
  function shares(offer, charge, calendar, ctx) {
    const w = offer.rules.map(() => 0), start = new Date(charge.start), end = new Date(charge.end);
    let n = 0;
    if (end > start) for (let t = start.getTime() + STEP / 2; t < end.getTime(); t += STEP, n++)
      w[ruleAt(offer, new Date(t), calendar, ctx)]++;
    if (n) return w.map(x => x / n);
    w[ruleAt(offer, start, calendar, ctx, true)] += charge.offPeakShare;
    w[ruleAt(offer, start, calendar, ctx, false)] += 1 - charge.offPeakShare;
    return w;
  }

  // Prix en vigueur à une date (AAAA-MM-JJ) : dernière date d'effet passée, sinon la plus ancienne connue.
  // Le serveur donne la liste [{since, price}] triée ; un prix du .env n'a pas de date d'effet
  const entryAt = (list, day) => list.filter(p => !p.since || p.since <= day).pop() || list[0];
  const priceAt = (list, day) => entryAt(list, day).price;

  // Coût d'une offre sur des recharges : {cost, kwh: [par règle], guessed: nombre de jours approchés,
  // before: recharges antérieures au premier tarif connu, comptées à ce tarif}
  function compute(offer, charges, ctx) {
    const calendar = calendarOf(offer, ctx), kwh = offer.rules.map(() => 0);
    const first = Object.values(offer.prices).map(list => list[0].since || "").sort().pop();
    let cost = 0, before = 0;
    charges.forEach(c => {
      const day = String(c.start).slice(0, 10);
      if (day < first) before++;
      shares(offer, c, calendar, ctx).forEach((share, i) => {
        kwh[i] += c.kwh * share;
        if (share) cost += c.kwh * share * priceAt(offer.prices[offer.rules[i].price], day);
      });
    });
    return { cost, kwh, guessed: calendar.guessed.size, before };
  }

  // Répartition de la période : « 60 % en heures creuses, 40 % … », parts vides omises
  function splitText(offer, kwh) {
    const total = kwh.reduce((a, b) => a + b, 0);
    const labels = offer.parts || [...new Set(offer.rules.map(r => r.part).filter(Boolean))];
    if (!total || !labels.length) return "";
    const parts = labels.map(label => [Math.round(100 * offer.rules.reduce((s, r, i) => s + (r.part === label ? kwh[i] : 0), 0) / total), label]);
    const shown = parts.filter(([p]) => p);
    return (shown.length ? shown : parts.slice(0, 1)).map(([p, label]) => `${p} % ${label}`).join(", ") + " sur la période";
  }

  // Remplace {price.x}, {hours.x}, {split} et {calendar} dans un texte de l'offre ; day : date des prix affichés
  function fill(text, offer, ctx, { day = "9999", result = null } = {}) {
    return text.replace(/\{(\w+)(?:\.(\w+))?\}/g, (_, kind, name) => {
      if (kind === "price") return ctx.format(priceAt(offer.prices[name], day));
      if (kind === "hours") return hoursLabel(hoursOf(offer, name, ctx));
      if (kind === "split") return splitText(offer, result.kwh);
      const n = result.guessed;
      return offer.calendar.label + (n ? `, ${n} jour(s) pas encore relu(s) approché(s) par Tempo` : "") + " (voir Méthode de calcul)";
    });
  }
  const detail = (offer, ctx, day, result) =>
    offer.detail.map(line => fill(line, offer, ctx, { day: day || "9999", result })).filter(Boolean).join("\n");
  // Date d'effet du tarif affiché ("" : prix du .env, sans date), et premier tarif connu
  const sinceAt = (offer, day) => Object.values(offer.prices).map(list => entryAt(list, day).since || "").sort().pop();
  const method = (offer, ctx) => offer.method ? fill(offer.method, offer, ctx) : "";

  return { compute, detail, method, sinceAt, isHoliday };
})();
if (typeof module !== "undefined") module.exports = Offers;
