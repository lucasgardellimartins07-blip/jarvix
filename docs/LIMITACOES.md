# Limitações conhecidas e pendências — Alpha 0.1.0

Estado em 25/11/2026. Itens marcados como **pendência** dependem de testes
práticos ou de decisão do autor; os demais são limitações aceitas nesta versão.

## Validação e compatibilidade

| Item | Situação |
|---|---|
| Hardware **comprovado** | só o PC de desenvolvimento: Ryzen 5 5600GT + Radeon RX 7600 (Vulkan, driver 32.0.32029.2010), Windows 11 Pro 26200 |
| Simulado nesse mesmo PC | sem driver Vulkan (cai para a CPU e avisa); CPU só com AVX (~3,0 s por comando); CPU sem AVX (~12,4 s) |
| **Pendência**: só em teoria | GPUs NVIDIA, Intel Arc, integradas AMD/Intel, CUDA (exige build com `-Cuda`), Windows 10 |
| **Pendência**: Windows limpo | o roteiro do Windows Sandbox (sem Python, sem VC++, sem rede, sem GPU) está pronto em `docs/TESTE_INSTALACAO.md`, mas não foi executado (precisa ativar o recurso como administrador) |
| **Pendência**: ruído contínuo | sem gravações de ruído contínuo, as falsas ativações **por hora** não foram medidas; só existem as frases sem a palavra (0 falsas ativações em 10 frases nos conjuntos de teste) |
| **Pendência**: uso diário | nenhum teste de uso cotidiano prolongado ainda |
| Conjuntos de teste pequenos | 37 comandos (Jarvix) e 25 (Atlas) no teste reservado; diferenças de 1 a 2 itens estão dentro do ruído |
| Voz sintética nas ferramentas | `offline_check`, `selftest` e o diagnóstico usam a voz SAPI, não voz humana |

## Instalador

- **Sem assinatura digital**: o Windows SmartScreen mostra "o Windows protegeu o
  computador" ao abrir o instalador baixado.
- Tamanho: instalador 1.188 MB; instalado ~2,2 GB (o PyTorch, usado pelo VAD, é a
  maior parte do Python privado).
- A pasta de instalação precisa ter **no máximo 100 caracteres** sem o suporte do
  Windows a caminhos longos.
- Telas do instalador testadas só no modo silencioso.
- O perfil **alta precisão** usa modelos que não vêm no instalador (turbo f16,
  turbo q5_0, small f16); sem eles o Jarvix usa os incluídos.
- O `commands.yaml` do usuário é copiado do padrão só na primeira execução:
  comandos novos de versões futuras não entram sozinhos.
- Sem atualização automática (por decisão: instalar a versão nova por cima).

## Reconhecimento e ativação

- Com GPU, o turbo às vezes **omite a palavra de ativação** no começo da frase,
  principalmente com ruído ("Reiniciar o computador" sem o "Atlas"): o comando
  não é executado (falha segura, sem ação errada).
- A palavra isolada dita com outra palavra colada pode não ativar (ex.: "Ei,
  Atlas" transcrito como "aAtlas").
- Com o ventilador perto do microfone (relação fala/ruído ~7 dB) a precisão cai;
  o ganho de 30× satura o início de algumas falas em silêncio, sem efeito medido
  no reconhecimento.
- Sem GPU, a latência fica em ~2,2 s (acima da meta de 2 s).
- O ditado longo foi validado em 5 textos; números, homófonos e termos técnicos
  em 32 frases (10 + 12 + 10, somando desenvolvimento e teste).

## Licenças

- O Jarvix **não tem licença própria** definida (decisão do autor).
- O **piper-tts é GPL-3.0-or-later** (embute o espeak-ng). O instalador já leva os
  textos da GPL e o código-fonte correspondente (piper1-gpl v1.8.0 e espeak-ng no
  commit 724808c). **Pendência**: entregar o Jarvix a terceiros, mesmo de graça,
  junto com um componente GPL no mesmo processo, sem uma licença compatível para o
  próprio Jarvix, continua em aberto. Alternativas em `docs/LICENCAS.md`.
- O primeiro commit do repositório (`3b9d0c5`) tem, no `config/commands.yaml` e
  no `scripts/modo_trabalho.bat`, nomes de pastas de projetos desta máquina. A
  versão atual usa exemplos (os comandos desta máquina ficam no
  `config/commands.local.yaml`, fora do git); o histórico não foi reescrito.

## Dependências e ambiente de desenvolvimento

- Gerar o instalador exige Windows x64 com Visual Studio Build Tools, Windows SDK,
  CMake, Vulkan SDK e Inno Setup (`docs/GERAR_VERSAO.md`).
- O whisper.cpp está fixado na tag v1.9.6; atualizar exige recompilar e refazer
  os testes de reconhecimento.
- O turbo q4_0 não é publicado oficialmente: é gerado do f16 oficial pelo
  `whisper-quantize` (determinístico; SHA-256 em `native/modelos_gerados.json`).
