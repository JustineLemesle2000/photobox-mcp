# photobox-mcp

Serveur MCP pour **concevoir** des albums photo Photobox (aucune fonction d'achat,
de panier ou de commande — volontairement).

Photobox n'a pas d'API publique : ce serveur utilise les API internes de l'éditeur web
(`editor.photobox.fr`, plateforme Albelli), retrouvées en lisant son code.

> ⚠️ Projet personnel **non officiel**, sans lien avec Photobox ni Albelli. Les API utilisées ne
> sont pas documentées et peuvent changer ou casser à tout moment. À utiliser sur ton propre compte,
> à tes risques. Aucun identifiant n'est stocké dans le code : la configuration OIDC publique de
> l'éditeur est lue sur sa page, et tes jetons restent dans `~/.config/photobox-mcp/`.

## Installation / connexion

```bash
cd photobox-mcp
uv sync
uv run playwright install chromium   # seulement si Google Chrome n'est pas installé
uv run photobox-mcp login            # ouvre Chrome : se connecter à Photobox une fois
```

Les jetons sont stockés dans `~/.config/photobox-mcp/tokens.json` (renouvelés automatiquement).
Si la session expire : relancer `photobox-mcp login`.

Déclarer le serveur dans Claude Code (depuis le dossier de travail de ton choix) :
`claude mcp add -s local photobox -- uv --directory <chemin>/photobox-mcp run photobox-mcp serve`

## Workflow

1. `list_albums` → `open_album(id)` (charge l'album en mémoire)
2. `upload_photos([dossier])`, `album_photos`, `preview_photos`
3. `layout_photos` (mise en page auto), `add_text`, `set_background_color`, `add_spreads`…
4. `preview_pages` pour vérifier visuellement
5. `save_album` — **fermer l'album dans l'éditeur web avant** (sinon il peut écraser les changements)

Rien n'est envoyé à Photobox avant `save_album`. Chaque enregistrement sauvegarde d'abord la
version précédente dans `~/.config/photobox-mcp/backups/<id>/`.

## Repères

- Unités en pouces, origine en haut à gauche de la page finie (fond perdu : ~0,18 po autour).
- Pages par index : 0 = couverture, 1 = première page, puis doubles pages (`spread`), dernière page.
- Livre portrait L 21×28 (PAP_348) : page 8,27 × 11,02 po, double page 16,54 × 11,02 po.

## Fichiers

- `auth.py` — connexion OIDC (login.albelli.com), rafraîchissement des jetons
- `client.py` — API projets (`savedprojects.ebt.infra.photos`) et photos (`storage.organise.photos`)
- `albx.py` — lecture/écriture du XML ALBX (pages, photos, textes, fonds)
- `layout.py` — mises en page automatiques (justifiée sans recadrage, grille)
- `render.py` — aperçu PNG local
- `server.py` — outils MCP
