# Ревью через Codex CLI

Владелец может оставить в открытом PR из этого репозитория новый комментарий
`@openai-review`. После команды можно указать фокус проверки до 2000 символов.
Редактирование комментария ревью не запускает.

[Точка входа](../.github/workflows/codex-cli-review.yml) из защищённой `main`
вызывает [общий workflow](https://github.com/fin-assist/agent-tooling/blob/main/.github/workflows/review.yml).
Правила базового коммита PR применяются вместе с центральными дополнениями.
На Mac ревьюер использует установленные там навыки. В журнале проверьте SHA
общего workflow, базы и ветки PR. Результат публикует отдельное задание GitHub
после повторной проверки ревизий.

[Настройка, проверка и откат](https://github.com/fin-assist/agent-tooling#readme)
описаны в agent-tooling. Локальная проверка точки входа выполняется командой
`python3 -B scripts/test_codex_cli_review.py`.
