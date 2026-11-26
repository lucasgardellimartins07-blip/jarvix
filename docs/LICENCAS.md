# Auditoria de licenças do Jarvix

Levantamento técnico feito em 25/11/2026 a partir dos metadados dos pacotes
instalados, dos arquivos de licença distribuídos e das páginas oficiais. **Não
é orientação jurídica**: antes de uma distribuição pública ou comercial,
confirme com quem cuida da parte legal. O Jarvix ainda **não tem licença
própria** (nenhum arquivo LICENSE); a escolha é do autor.

Inventário completo das 66 dependências Python (diretas e transitivas),
gerado da `.venv` validada: [licencas_dependencias.csv](licencas_dependencias.csv).

## Resumo

| Tipo | Quantos | Quais |
|---|---|---|
| Permissivas (MIT, BSD, Apache-2.0, PSF, ISC...) | 61 | numpy, scipy, torch, torchaudio, onnxruntime, silero-vad, speechbrain, rapidfuzz, PyYAML, requests, selenium, Pillow, sounddevice, comtypes... |
| Copyleft por arquivo (MPL-2.0) | 3 | pyttsx3, certifi, tqdm |
| Copyleft fraca (LGPL-3.0) | 1 | pystray |
| **Copyleft forte (GPL-3.0-or-later)** | **1** | **piper-tts** (embute o espeak-ng) |

O **Unidecode** (GPL) foi substituído por `jarvix/textfold.py` (biblioteca
padrão `unicodedata`): mesmo resultado em todas as 2.624 linhas de texto real do
projeto e das transcrições, exceto "23°C", que passou de "23degc" para "23 c".

## Componentes nativos e modelos distribuídos no pacote

| Componente | Licença | Obrigação ao redistribuir |
|---|---|---|
| whisper.cpp v1.9.6 + ggml (`jarvix\bin\whispercpp`) | MIT | manter o aviso de copyright (`LICENSE-whisper.cpp.txt` já vai junto) |
| Runtime Visual C++ 14.44 (msvcp140, vcruntime140, vcruntime140_1, vcomp140) | redistribuível da Microsoft (licença do Visual Studio) | só os arquivos da pasta `VC\Redist`, sem modificar |
| Modelos Whisper ggml (tiny a large-v3-turbo) e as quantizações geradas aqui | MIT (OpenAI) | manter o aviso; as quantizações são obra derivada sob a mesma MIT |
| Voz Piper `pt_BR-cadu-medium` | repositório rhasspy/piper-voices marcado MIT; MODEL_CARD: dataset CC0 | manter o MODEL_CARD junto (vai no pacote) |
| Silero VAD (dentro do pacote silero-vad) | MIT | aviso no pacote Python |
| ECAPA (SpeechBrain, só com a trava por voz) | Apache-2.0 | aviso; baixado só se `speaker.enabled` |
| espeak-ng (dentro do piper-tts, dados em `piper\espeak-ng-data`) | GPL-3.0-or-later | ver abaixo |

`vulkan-1.dll` não vai no pacote: vem do driver da placa de vídeo.

## O que pesa numa distribuição proprietária

1. **piper-tts / espeak-ng (GPL-3.0-or-later).** O projeto Piper passou de MIT
   para GPL-3 na mesma versão em que passou a embutir o espeak-ng (notas de
   versão do OHF-Voice/piper1-gpl); o repositório MIT antigo foi arquivado.
   O Jarvix importa o piper no mesmo processo Python. Distribuir os dois
   juntos, sem o Jarvix ser GPL-compatível, é o ponto de maior risco.
2. **pystray (LGPL-3.0).** Uso como biblioteca Python separada, sem modificar,
   costuma ser aceitável em software proprietário, desde que o usuário possa
   trocá-la (ela fica como pacote na `.venv`) e o aviso de licença acompanhe.
3. **MPL-2.0 (pyttsx3, certifi, tqdm).** Copyleft só nos arquivos deles: sem
   modificá-los, basta manter os avisos.

## Piper: alternativas para uma distribuição proprietária

A parte GPL está no **fonetizador** (espeak-ng), não na voz: o modelo ONNX da
cadu roda no onnxruntime (MIT). Alternativas, da menos para a mais invasiva:

| Opção | Mantém a voz cadu | Offline | Esforço | Risco / observação |
|---|---|---|---|---|
| A. Jarvix sob licença compatível com GPL-3 | sim | sim | nenhum | decisão de licença do autor |
| B. Piper como **processo separado** (o Jarvix fala com um executável/serviço do Piper por stdin/stdout, sem importar a biblioteca) | sim | sim | médio (processo persistente para não perder latência) | separação por processo é o modelo usual de "agregação" na GPL; o binário do Piper continua GPL (código-fonte dele precisa acompanhar ou ser oferecido); confirmar juridicamente |
| C. Trocar só o fonetizador por um próprio de pt-BR (regras), gerando os mesmos fonemas que a voz espera | sim | sim | alto | qualidade da pronúncia precisa ser medida; sem dependência GPL |
| D. Voz do Windows (SAPI / OneCore), já é a reserva | não (robótica) | sim | nenhum | licença do próprio Windows; qualidade bem inferior |
| E. Outra voz neural com licença permissiva | não | sim | médio/alto | Kokoro-82M tem pesos Apache-2.0 e vozes pt-BR (pf_dora, pm_alex, pm_santa), mas não confirmei se o pt-BR dele depende do espeak-ng; MMS-TTS (Meta) é CC-BY-NC (não comercial): descartado |

Recomendação técnica: decidir primeiro a licença (A). Se ela tiver de ser
proprietária, a opção B preserva a voz escolhida e o funcionamento offline com
o menor esforço; a C elimina a GPL mas exige um fonetizador novo e medição de
qualidade. Nenhuma troca foi feita: o Piper continua como está.

## Fontes

- [OHF-Voice/piper1-gpl, notas de versão](https://github.com/OHF-Voice/piper1-gpl/releases) (troca para GPL-3 junto com a incorporação do espeak-ng)
- [eSpeak / espeak-ng (GPL-3)](https://en.wikipedia.org/wiki/ESpeak)
- [rhasspy/piper-voices, pt (licença do repositório)](https://huggingface.co/rhasspy/piper-voices/tree/v1.0.0/pt)
- [hexgrad/Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M) e [hexgrad/kokoro](https://github.com/hexgrad/kokoro)
- [Análise do Piper (promptquorum, fonte secundária)](https://www.promptquorum.com/power-local-llm/piper-tts-review)
- Metadados dos pacotes (`importlib.metadata`) e os arquivos `LICENSE`/`MODEL_CARD` distribuídos
