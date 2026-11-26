# Instalar, atualizar e desinstalar o Jarvix (Alpha 0.1.0)

## Instalar

1. Execute **`Jarvix-Setup-0.1.0-alpha-x64.exe`**. Não precisa de internet,
   de Python nem de nenhuma ferramenta: tudo vem dentro do instalador.
2. Escolha a pasta. O padrão é `%LOCALAPPDATA%\Programs\Jarvix` (só para o seu
   usuário, sem pedir senha de administrador). Para instalar para todos os
   usuários, escolha essa opção na primeira tela (pede administrador).
   - A pasta pode ter espaços e acentos, mas precisa ter **no máximo 100
     caracteres** (limite do Windows sem "caminhos longos"); o instalador avisa.
3. Marque os atalhos que quiser (área de trabalho, iniciar com o Windows).
4. No fim, deixe marcado "Iniciar o Jarvix agora". Em alguns segundos aparece o
   ícone perto do relógio e o aviso **"Pronto. Diga 'Atlas'."**

Na primeira execução o Jarvix mede a placa de vídeo contra o processador (~10 s)
e guarda o resultado; depois disso inicia em ~5 s.

Requisitos (pelo que foi medido; veja "Compatibilidade" no README):

| | Mínimo | Recomendado |
|---|---|---|
| Windows | 10 (1809) ou 11, 64 bits | 11 |
| Processador | x64 com AVX | AVX2 e 6 núcleos ou mais |
| Memória | 4 GB livres | 8 GB |
| Placa de vídeo | nenhuma (usa o processador) | com driver Vulkan e ~1 GB de memória livre |
| Disco | ~2,5 GB | ~3 GB |
| Microfone | o padrão do Windows | headset ou microfone de mesa |

## Usar

| Atalho (menu Iniciar > Jarvix) | O que faz |
|---|---|
| **Jarvix** | inicia o assistente (ícone perto do relógio) |
| **Configurar o Jarvix** | microfone, teste de reconhecimento, palavra de ativação, teste de voz, hardware, perfil de desempenho, abrir as configurações, iniciar/encerrar |
| **Diagnóstico do Jarvix** | processador, placa de vídeo, Vulkan, modelo escolhido e velocidade; salva `diagnostico_jarvix.json` (sem nome de usuário nem do computador) |
| **Jarvix (monitor)** | o assistente mostrando o que ouve e o que faz (para calibrar) |

O ícone da bandeja também tem "Configurar...", "Pausar escuta", "Abrir log" e "Sair".

## Onde ficam os arquivos

| O quê | Onde | Na atualização | Na desinstalação |
|---|---|---|---|
| Programa (`Jarvix.exe`, `runtime\`, `app\`) | pasta da instalação | substituído | removido |
| Modelos (`models\`) | pasta da instalação | só os que faltarem são gravados | removidos |
| Suas preferências (`settings.local.yaml`) e comandos (`commands.yaml`) | `%LOCALAPPDATA%\Jarvix\config` | preservados | preservados (o desinstalador pergunta) |
| Logs, perfis de voz, cache, gravações | `%LOCALAPPDATA%\Jarvix` | preservados | preservados (o desinstalador pergunta) |

Para mudar algo à mão, use "Configurar o Jarvix > 7. Abrir as configurações": ele
abre o `settings.local.yaml` (que tem prioridade sobre o padrão do programa) e o
seu `commands.yaml`.

## Atualizar

Execute o instalador da versão nova por cima; ele fecha o Jarvix aberto,
substitui o programa e mantém as suas configurações, comandos, perfis de voz,
gravações e os modelos que já estavam lá. A versão instalada aparece em
"Configurar o Jarvix" e no ícone da bandeja.

Observação da Alpha: o `commands.yaml` do usuário é copiado do padrão só na
primeira execução. Comandos novos de uma versão futura não entram sozinhos nele;
o padrão novo fica em `<pasta da instalação>\app\config\commands.yaml` para comparar.

## Desinstalar

Configurações do Windows > Aplicativos > Jarvix > Desinstalar (ou "Desinstalar o
Jarvix" no menu Iniciar). O programa e os modelos são removidos. No fim ele
pergunta se deve apagar também `%LOCALAPPDATA%\Jarvix` (configurações, logs,
perfis de voz e gravações); a resposta padrão é **Não**. Numa desinstalação
silenciosa (`/VERYSILENT`) os seus dados nunca são apagados.

## Problemas comuns

| Sintoma | O que fazer |
|---|---|
| "O Jarvix não encontrou um microfone utilizável" | conecte um microfone e escolha-o em Configurações > Som > Entrada |
| Não acorda | "Configurar > 2. Testar o reconhecimento"; depois "3. Trocar a palavra de ativação" (tem calibração) |
| Lento | "Diagnóstico do Jarvix": se a placa de vídeo não aparecer no Vulkan, atualize o driver do fabricante |
| Voz robótica | o Piper não carregou e ficou a voz do Windows: veja "Abrir log" |
| Instalador diz que a pasta é longa demais | escolha algo como `C:\Jarvix` |

Logs: `%LOCALAPPDATA%\Jarvix\logs\jarvix.log`. Por privacidade, o que ele ouve
sem a palavra de ativação não é gravado em texto.

## Instalação silenciosa (para testes)

```powershell
Jarvix-Setup-0.1.0-alpha-x64.exe /VERYSILENT /SUPPRESSMSGBOXES /DIR="C:\Jarvix" /TASKS=""
"C:\Jarvix\unins000.exe" /VERYSILENT
```
