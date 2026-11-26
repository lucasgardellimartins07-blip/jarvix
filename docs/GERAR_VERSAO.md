# Gerar uma versão nova do instalador

Só no PC de desenvolvimento. O usuário final não precisa de nada disto.

## Ferramentas (uma vez)

```powershell
winget install Python.Python.3.11
winget install Kitware.CMake
winget install Microsoft.VisualStudio.2022.BuildTools --override "--passive --wait --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
winget install Microsoft.WindowsSDK.10.0.26100
winget install KhronosGroup.VulkanSDK
winget install JRSoftware.InnoSetup
```

## Passos

1. **Versão**: edite `__version__` em `jarvix/__init__.py` (ex.: `0.2.0-alpha`).
   É a única fonte: instalador, `version.json`, bandeja e configuração leem dela.
2. **Ambiente validado**: a `.venv` precisa estar com as versões testadas. O
   instalador leva exatamente o que estiver nela (`pip list` vira o
   `requirements.lock`).
3. **whisper.cpp** (só se mudar a versão dele ou a ponte nativa):
   `powershell -ExecutionPolicy Bypass -File native\build_whisper.ps1`
4. **Modelos**: `.venv\Scripts\python tools\warmup.py --verificar` (os essenciais
   são listados em `installer/prepare_build.py`, `ESSENTIAL_MODELS`).
5. **Testes**: `.venv\Scripts\python -m unittest discover -s tests` e
   `.venv\Scripts\python tools\offline_check.py` (GPU) e `--device cpu`.
6. **Instalador**:
   `powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1`
   Saída: `installer\_saida\Jarvix-Setup-<versão>-x64.exe` e o `.sha256`.
7. **Teste de instalação**: `installer\testar_instalador.ps1` (instala em pasta
   com espaço e acento, valida, atualiza preservando configuração, desinstala)
   e o roteiro de Windows Sandbox em `docs/TESTE_INSTALACAO.md`.

## O que o build faz (installer/prepare_build.py)

| Parte | Origem |
|---|---|
| `runtime\` | Python 3.11.9 embeddable oficial (SHA-256 fixado; executáveis assinados pela PSF) + dependências instaladas com `pip --target` a partir dos wheels das versões exatas da `.venv` + runtime do Visual C++ (app-local, da pasta `VC\Redist` do Build Tools) |
| `app\` | `jarvix\` (com `bin\whispercpp`), `tools\`, `tests\`, `docs\`, `config\` (o `commands.yaml` de distribuição desliga o "modo trabalho", que é desta máquina), roteiros, `version.json`, `instalacao.json` (marca que manda os dados do usuário para `%LOCALAPPDATA%\Jarvix`), `modelos.json` (SHA-256 dos modelos) |
| `models\` | turbo q4_0, small q8_0 e q5_0, voz cadu e ECAPA |
| `licencas\` | avisos de terceiros, licenças e o código-fonte do piper-tts (GPL-3.0) |
| `Jarvix.exe` | `installer\launcher\launcher.c` (C puro, `/MT`, sem console) |

O build falha se encontrar dados pessoais conhecidos (nomes, caminhos desta
máquina, gravações, `settings.local.yaml`, `voices`, `logs`) e se o Python
privado não importar as dependências.

## Atualizações e compatibilidade de dados

* O `AppId` do `installer\jarvix.iss` nunca muda: é ele que faz a versão nova
  substituir a antiga.
* Programa e Python são apagados e regravados a cada versão (`[InstallDelete]`);
  os modelos só são gravados se ainda não existirem (o nome identifica o
  conteúdo). Um modelo novo precisa de um **nome novo**.
* Dados do usuário (`%LOCALAPPDATA%\Jarvix`) nunca são tocados pelo instalador.
  Uma mudança de formato no `settings.local.yaml` precisa de migração no
  `jarvix/config.py` (como já existe para o antigo `wake.word`).

## Licenças ao distribuir (mesmo de graça)

Antes de entregar o instalador a terceiros, leia `docs/LICENCAS.md`. Resumo: o
piper-tts é GPL-3.0-or-later; o instalador já leva o texto da GPL e o
código-fonte correspondente do piper-tts em `licencas\`. Distribuir o Jarvix
junto com o Piper sem uma licença compatível para o próprio Jarvix é o ponto em
aberto da auditoria (decisão do autor).
