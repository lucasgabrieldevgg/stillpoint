# Stillpoint

[English](README.md) · Português

**Um gerenciador de pressão de memória que realmente gerencia.** Quando a memória aperta, a maioria das ferramentas mostra uma barra colorida e para por aí. O Stillpoint mede o quanto a máquina está perto de travar e toma passos pequenos e reversíveis para isso não acontecer: protege o app que você está usando, freia um app pesado esquecido em segundo plano e pode pausar um que você esqueceu aberto. Nada é fechado à força, e toda mudança pode ser desfeita.

Essencial por padrão: servidores de áudio e entrada, painel, sessão, terminal e qualquer app com sessão viva (conversa, chamada, documento aberto) nunca são freados nem congelados — nem pela automação, nem por clique. Se o freio piorar as travadas, o Stillpoint solta o freio e para sozinho por dez minutos.

![Stillpoint no Linux](docs/screenshot-linux.svg)

## Baixar

**Release mais recente: v0.1.2** — instaladores prontos, sem precisar de Python:

**Windows** — baixe e execute o `.exe`:

https://github.com/lucasgabrieldevgg/stillpoint/releases/download/v0.1.2/Stillpoint-v0.1.2-windows-x64.exe

**Linux** — baixe o tarball, descompacte e instale (sem root, instala em `~/.local`):

https://github.com/lucasgabrieldevgg/stillpoint/releases/download/v0.1.2/stillpoint-v0.1.2-linux.tar.gz

```bash
tar -xzf stillpoint-v0.1.2-linux.tar.gz && cd stillpoint-*-linux
./packaging/install.sh
stillpoint
```

Todas as releases:

https://github.com/lucasgabrieldevgg/stillpoint/releases

Aviso honesto: o `.exe` do Windows ainda não foi testado numa máquina Windows de
verdade e, como não tem assinatura digital, o SmartScreen pode avisar sobre editor
desconhecido na primeira abertura. Leia [WINDOWS.md](WINDOWS.md) para saber exatamente
o que funciona e o que é estimativa.

Prefere rodar a partir do código-fonte? Baixe, descompacte e instale:

https://github.com/lucasgabrieldevgg/stillpoint/archive/refs/heads/main.zip

```bash
unzip stillpoint-main.zip && cd stillpoint-main
./packaging/install.sh
stillpoint
```

Windows a partir do código (porte PySide6):

```bat
pip install --user PySide6
python -m stillpoint.win.app_win
```

Para gerar um `Stillpoint.exe` de arquivo único você mesmo (no Windows):
`pyinstaller --noconsole --onefile --name Stillpoint stillpoint/win/app_win.py`.

## O que ele realmente muda

No Linux, o kernel já expõe tudo o que é preciso para dividir memória entre apps: control groups (cgroup v2). O Stillpoint usa isso com as permissões que o usuário já tem — sem root, sem pacotes novos.

| Ação | O que faz | Mecanismo |
| --- | --- | --- |
| Proteger | O app em foco é atendido antes dos outros | `memory.low` + `memory.swap.high` no cgroup do app |
| Frear | App pesado em segundo plano devolve memória sem ser fechado | `memory.high` (teto suave: continua rodando, mais devagar) |
| Pausar | App esquecido para de usar CPU e memória, mantendo o estado | `cgroup.freeze` |
| Abrir protegido | App sem escopo próprio abre já protegido | `systemd-run --user --scope` |
| Desfazer | Restaura o valor exato que cada arquivo tinha antes | pilha de valores anteriores, aplicada também ao sair |

Medições na máquina-alvo (Intel Celeron 3205U, 3,7 GiB de RAM, HDD): frear um app de teste de 700 MB liberou ≈ 300 MB para o sistema sem fechar nada; a automação reduziu a pressão de memória de **67,2 % para 36,1 %** na mesma carga; o próprio Stillpoint custa cerca de **60 MB**.

O medidor não é "RAM livre" (número que mente no Linux). É **pressão de memória** (PSI): a porcentagem do tempo em que o sistema ficou travado esperando memória nos últimos 10 segundos.

## Instalar (Linux)

Requer Python 3, GTK 3 e Cairo — pacotes que o desktop já traz no Linux Mint, Ubuntu, Debian, Fedora e Arch (`python3-gi`, `python3-cairo`).

```bash
git clone https://github.com/lucasgabrieldevgg/stillpoint.git && cd stillpoint
./packaging/install.sh              # instala em ~/.local, adiciona entrada no menu
./packaging/install.sh --autostart  # também abre com a sessão
stillpoint                          # executar
./packaging/install.sh --uninstall  # remover o que instalou
```

Fechar a janela deixa o Stillpoint na bandeja. Clique esquerdo abre a janela; clique direito tem o essencial: abrir, cuidar automaticamente, soltar tudo, sair.

## Windows

Há um porte em `stillpoint/win/` (PySide6, Win32 via `ctypes`, ícone na bandeja, abrir no login). O Windows não tem equivalente a `memory.low`/`memory.high`, então o porte é honesto sobre os limites: freia com prioridade e EcoQoS, libera memória com working-set trimming, e a leitura de pressão é uma **estimativa**. Leia [WINDOWS.md](WINDOWS.md) antes de julgar.

## Por que não só "liberar memória"?

Porque no Linux "liberar memória" é em grande parte teatro: o kernel já recupera o cache de páginas quando precisa, e descartá-lo deixa a próxima abertura mais lenta. As páginas que doem são as dos apps de verdade, e o jeito honesto de recuperá-las é dar um teto ao app (frear), mover a memória fria dele para o swap, ou pausá-lo — que é o que o Stillpoint faz.

Duas coisas que ele deliberadamente **não** faz: rodar `drop_caches` e mexer em ajustes que precisam de root (swappiness, zram, readahead de disco).

## Licença

MIT. Fontes: Inter e Silkscreen, ambas SIL Open Font License, licenças em `data/fonts/`.
