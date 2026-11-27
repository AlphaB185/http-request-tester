"""Politique de rotation de sessions proxy (changement d'IP de sortie).

Beaucoup de fournisseurs résidentiels encode la session dans l'identifiant :
``pool-premium-cc-fr-sid-12345678-ttl-60``. Changer le ``sid`` suffit à obtenir
une IP différente, sans toucher au mot de passe ni au port.

Mesure terrain (Ticketmaster, proxys résidentiels FR) : **5 requêtes par IP**
puis ``403 {"response":"block"}``. Au-delà, il faut une nouvelle IP.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field

_SID = re.compile(r"sid[-_](\d+)")


@dataclass
class SessionRotator:
    """Remplace le jeton de session dans un gabarit d'identifiant proxy."""

    template: str = "pool-premium-cc-fr-sid-{sid}-ttl-60"
    quota: int = 5
    _used: int = field(default=0, init=False)
    _current: str = field(default="", init=False)

    def next_username(self, *, force: bool = False) -> str:
        """Renvoie l'identifiant courant, ou en forge un neuf quand le quota est atteint."""
        if self._current and not force and self._used < self.quota:
            return self._current
        self._current = self.template.format(sid=random.randint(10_000_000, 99_999_999))
        self._used = 0
        return self._current

    def consume(self) -> None:
        """À appeler après chaque requête réussie."""
        self._used += 1

    @property
    def exhausted(self) -> bool:
        return self._used >= self.quota

    @staticmethod
    def from_reference(username: str, *, template: str | None = None, quota: int = 5) -> "SessionRotator":
        """Construit un gabarit à partir d'un identifiant réel (sid remplacé par ``{sid}``)."""
        if template is None:
            template = _SID.sub("sid-{sid}", username)
        return SessionRotator(template=template, quota=quota)
