"""Préférences d'affichage du menu ⚙️ Paramètres, communes à tous les appareils (DATA_DIR/settings.json).

Seul l'affichage est réglable ici : offres et carburants comparés, période à l'ouverture. Les prix, consommations et
secrets restent dans .env, qui donne aussi les valeurs par défaut. Le fichier ne garde que ce qui en diffère :

    {"global": {"offers": ["base"], "fuels": [], "period": "season"}, "vehicles": {"<véhicule>": {…}}}

Cascade : réglage du véhicule, sinon réglage global, sinon .env. Le menu n'écrit que le niveau global tant que le
dashboard ne suit qu'un véhicule.
"""
import json
import logging
import os
import threading

# Périodes proposées par la page ; "" = dernière période choisie sur l'appareil
PERIODS = ("", "all", "season", "prevseason", "last12", "year", "month", "prevmonth")
LISTS = {"offers": "offre", "fuels": "carburant"}

log = logging.getLogger("ev-dashboard")


class Settings:
    def __init__(self, data_dir, choices, defaults):
        """choices et defaults : {"offers": [identifiants], "fuels": [clés]}, dans l'ordre d'affichage."""
        self.file = os.path.join(data_dir, "settings.json") if data_dir else None
        self.choices, self.defaults = choices, dict(defaults, period="")
        self.lock = threading.Lock()
        self.stored = self.read()

    def read(self):
        """Contenu du fichier ; absent ou illisible, les valeurs de .env s'appliquent."""
        stored = {}
        if self.file and os.path.isfile(self.file):
            try:
                with open(self.file, encoding="utf-8") as f:
                    stored = json.load(f)
                if not isinstance(stored, dict):
                    raise ValueError("objet JSON attendu")
            except (OSError, ValueError) as exc:
                log.warning("paramètres : fichier illisible, valeurs de .env appliquées (%s)", exc)
                stored = {}
        level = stored.get("global")
        vehicles = stored.get("vehicles")
        return {"global": level if isinstance(level, dict) else {},
                "vehicles": vehicles if isinstance(vehicles, dict) else {}}

    def usable(self, key, value):
        """Valeur enregistrée encore applicable, ou None : un choix retiré depuis de .env ou de tariffs/ est ignoré."""
        if key == "period":
            return value if isinstance(value, str) and value in PERIODS else None
        if not isinstance(value, list):
            return None
        kept = [c for c in self.choices[key] if c in value]
        return kept if kept or not value else None

    def get(self, vehicle=None):
        """Réglages en vigueur : {"offers", "fuels", "period"}."""
        with self.lock:
            level = self.stored["vehicles"].get(vehicle)
            levels = [level if isinstance(level, dict) else {}, self.stored["global"]]
        out = {}
        for key, default in self.defaults.items():
            values = (self.usable(key, lv[key]) for lv in levels if key in lv)
            out[key] = next((v for v in values if v is not None), default)
        return out

    def check(self, values):
        """Réglages reçus de la page, vérifiés et remis dans l'ordre d'affichage ; ValueError sinon."""
        if not isinstance(values, dict) or set(values) != set(self.defaults):
            raise ValueError(f"réglages attendus : {', '.join(self.defaults)}")
        out = {}
        for key, label in LISTS.items():
            value = values[key]
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ValueError(f"« {key} » attend une liste")
            if set(value) - set(self.choices[key]):
                raise ValueError(f"{label} hors de la liste proposée")
            out[key] = [c for c in self.choices[key] if c in value]
        if not isinstance(values["period"], str) or values["period"] not in PERIODS:
            raise ValueError("période inconnue")
        out["period"] = values["period"]
        return out

    def save(self, values):
        """Enregistre les réglages globaux. ValueError s'ils sont invalides, OSError si l'écriture échoue."""
        self.write({k: v for k, v in self.check(values).items() if v != self.defaults[k]})

    def reset(self):
        """Retour aux valeurs de .env."""
        self.write({})

    def write(self, level):
        if not self.file:
            raise OSError("aucun dossier de données (DATA_DIR)")
        with self.lock:
            stored = dict(self.stored, **{"global": level})
            tmp = self.file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(stored, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.file)
            self.stored = stored
