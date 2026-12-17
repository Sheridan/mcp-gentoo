# Нужно ещё сделать

## shell
- разрешить shell для валидации конфигов?

## обновление
- [x] Deep, newuse не только для сетов — сделано в `unify-install-tools`: единый `install_packages` с флагами update/deep/newuse/changed_use

## диагностика резолвера (отложено из unify-install-tools)
- `--backtrack=N` (int; дефолт хоста 20; настроенный лимит виден в `resolution.max_backtrack` отчёта)
- `--verbose-conflicts` (разворачивает родителей слот-конфликта; осмыслен только вместе с расширением capture)
- расширение capture в `PlanCapture`/раннере: детали слот-конфликтов и блок «The following packages are causing rebuilds» (depgraph.py:1146-1158) в ограниченные поля отчёта; каждую новую грамматику сначала верифицировать живыми захватами на QEMU-стенде
- `--verbose-missing-ebuilds` / `--verbose-slot-rebuilds` как параметры не нужны: дефолт y; вывод missing-ebuilds уже попадает в `notes`, slot-rebuilds-вывод пока отбрасывается
- улики и форматы вывода: `openspec/changes/unify-install-tools/design.md` (таблица фактов) и traps 63–68

## история
- история сборок/удалений за последние x времени

## установка
- В install status рекомендовать посмотреть историю сборки с момента последнего вызова
