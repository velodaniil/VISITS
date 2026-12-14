"""Справочники водителей и автомобилей и очередь заявок (файл data.json)."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

# вид записи -> (все поля, обязательные поля)
FIELDS = {
    "drivers": (("last", "first", "middle", "passport"), ("last", "first", "passport")),
    "vehicles": (("number", "trailer"), ("number",)),
    "queue": (("driverId", "vehicleId", "trailer", "container", "booking"),
              ("driverId", "vehicleId", "container", "booking")),
}
LABELS = {
    "last": "Фамилия", "first": "Имя", "middle": "Отчество", "passport": "Номер паспорта",
    "number": "Номер автомобиля", "trailer": "Номер прицепа", "driverId": "Водитель",
    "vehicleId": "Автомобиль", "container": "Номер контейнера", "booking": "Номер букинга",
}
UPPERCASE = {"number", "trailer", "container", "booking"}


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = {kind: [] for kind in FIELDS}
        if path.exists():
            # Повреждённый файл не затираем: программа остановится с ошибкой.
            self.data.update(json.loads(path.read_text(encoding="utf-8")))

    def _write(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)  # старый файл цел, пока новый не записан полностью

    def find(self, kind: str, item_id: str) -> dict | None:
        return next((i for i in self.data[kind] if i["id"] == item_id), None)

    def save(self, kind: str, item: dict) -> None:
        """Создать запись (без id) или изменить существующую (с id)."""
        fields, required = FIELDS[kind]
        clean = {}
        for name in fields:
            value = item.get(name)
            # trailer=None в заявке значит «брать из справочника автомобилей».
            if kind == "queue" and name == "trailer" and value is None:
                clean[name] = None
                continue
            value = " ".join(str(value or "").split())
            clean[name] = value.upper() if name in UPPERCASE else value
        missing = [LABELS[n] for n in required if not clean[n]]
        if missing:
            raise ValueError("Заполните: " + ", ".join(missing))
        if kind == "queue":
            if not self.find("drivers", clean["driverId"]):
                raise ValueError("Такого водителя нет в справочнике")
            if not self.find("vehicles", clean["vehicleId"]):
                raise ValueError("Такого автомобиля нет в справочнике")

        if item.get("id"):
            existing = self.find(kind, item["id"])
            if existing is None:
                raise ValueError("Запись уже удалена")
            existing.update(clean)
        else:
            self.data[kind].append({"id": uuid.uuid4().hex, **clean})
        self._write()

    def delete(self, kind: str, item_id: str) -> None:
        link = {"drivers": "driverId", "vehicles": "vehicleId"}.get(kind)
        if link and any(a[link] == item_id for a in self.data["queue"]):
            raise ValueError("Запись используется в заявке из очереди. Сначала измените или удалите заявку.")
        self.data[kind] = [i for i in self.data[kind] if i["id"] != item_id]
        self._write()

    def reorder(self, ids: list[str]) -> None:
        by_id = {a["id"]: a for a in self.data["queue"]}
        if len(ids) != len(by_id) or set(ids) != set(by_id):
            raise ValueError("Очередь изменилась, повторите перестановку")
        self.data["queue"] = [by_id[i] for i in ids]
        self._write()

    def application(self, item: dict) -> dict:
        """Заявка со всеми полями раскрытыми — понадобится для автооформления."""
        driver = self.find("drivers", item["driverId"])
        vehicle = self.find("vehicles", item["vehicleId"])
        trailer = vehicle["trailer"] if item["trailer"] is None else item["trailer"]
        return {
            **{k: driver[k] for k in FIELDS["drivers"][0]},
            "number": vehicle["number"],
            "trailer": trailer,
            "container": item["container"],
            "booking": item["booking"],
        }
