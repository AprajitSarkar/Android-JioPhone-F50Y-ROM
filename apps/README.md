# Curated Open-Source KaiOS Apps for LYF F50Y

Downloaded `.zip` packages are ignored in Git to respect upstream release/SDK licenses and avoid binary bloat.
Run:

```bash
python tools/f50y_fetch_apps.py --install --wait 120
```

This fetches and verifies the following packages directly from their official upstream repositories into `apps/`:

| Package | App Name | Type | Upstream Repository |
|---|---|---|---|
| `Frogr_1.0.1.zip` | Frogr (Frogger) | Privileged | https://github.com/Tombarr/kaios-frogger |
| `PakMan-1.0.4.zip` | Pak-Man | Privileged | https://github.com/Tombarr/pacman-kaios |
| `user-sudoku.zip` | User's Sudoku | Web (MIT) | https://github.com/user18130814200115-2/User-s-sudoku |
| `wallace-toolbox.zip` | Wallace Toolbox | Certified (Unlicense) | https://github.com/bananahackers/wallace-toolbox |
