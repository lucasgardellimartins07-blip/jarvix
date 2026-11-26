# Teste de instalação do Jarvix

Dois roteiros: um Windows limpo no **Windows Sandbox** (rápido, sem rede, sem
GPU) e **computadores físicos** (GPU real, microfone real). Anote o resultado
de cada máquina na tabela do fim; só ela pode ser chamada de "compatibilidade
comprovada".

## 0. Gerar o instalador (no PC de desenvolvimento)

```powershell
powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1
powershell -ExecutionPolicy Bypass -File installer	estar_instalador.ps1   # teste completo neste PC
```

Saída: `installer\_saida\Jarvix-Setup-<versão>-x64.exe` (Python privado,
dependências, runtime do Visual C++, whisper.cpp, modelos essenciais, voz e
licenças; nada é baixado na instalação). Veja docs/GERAR_VERSAO.md.

## 1. Windows Sandbox (Windows 10/11 Pro, Enterprise ou Education)

1. Habilite uma vez (PowerShell como administrador, depois reinicie):
   `Enable-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -All`
2. Copie para `C:\JarvixPacote\`: o `Jarvix-Setup-*.exe`,
   `installer\testar_instalador.ps1` e `docs\teste_sandbox\teste_sandbox.ps1`.
3. Dê duplo clique em `docs\teste_sandbox\jarvix.wsb`. O Sandbox abre **sem
   rede e sem GPU** e roda o teste sozinho: instala numa pasta com espaço e
   acento, valida, abre pelo Jarvix.exe, encerra, atualiza preservando a
   configuração, desinstala e reinstala.
4. Antes de fechar, copie `C:\JarvixTeste\resultado_sandbox.txt` para fora (o
   Sandbox apaga tudo ao fechar).

O que este teste comprova:

| Item | Como aparece no resultado |
|---|---|
| Windows sem Python e sem runtime do VC++ | "python no PATH: False" e "msvcp140.dll no sistema: False"; o Jarvix usa o Python e o runtime privados |
| Instalação 100% offline | "Adaptadores de rede ativos: 0" |
| Instalar, abrir, encerrar, atualizar, desinstalar, reinstalar | tabela final do testar_instalador.ps1 |
| Sem GPU: fallback para a CPU | "nenhuma GPU utilizável" no diagnóstico |
| Núcleo de voz offline | offline_check "TUDO OK" |
| Testes | "OK" no unittest |

O Sandbox não tem a GPU real nem, em geral, microfone: não serve para medir
latência de uso nem Vulkan.

## 2. Computadores físicos

Em cada máquina (de preferência: uma com GPU NVIDIA, uma com Intel Arc ou
integrada Intel, uma com Radeon integrada, uma só com CPU e uma bem antiga):

1. Execute o `Jarvix-Setup-*.exe` (pasta padrão, ou uma com espaço e acento).
2. Menu Iniciar > "Diagnóstico do Jarvix" e guarde o
   `%LOCALAPPDATA%\Jarvix\diagnostico_jarvix.json` (sem nome de usuário nem do computador).
3. Diga 10 vezes "Atlas, que horas são?" e 10 vezes "Atlas" + (pausa) + "abre o
   YouTube" com o "Jarvix (monitor)" do menu Iniciar aberto; conte as ativações e os acertos.
4. Deixe ligado 30 minutos com a rotina normal (conversa, TV) e anote quantas
   vezes ele acordou sozinho (o monitor mostra cada ativação).
5. Teste uma pasta com acento (por exemplo `C:\Usuários\Teste\Jarvix`, se o
   caminho for curto o bastante).

## 3. Registro de compatibilidade

| Máquina | CPU | GPU / driver | Windows | Backend escolhido | Latência p50 | Ativação | Falsas ativações | Resultado |
|---|---|---|---|---|---|---|---|---|
| Desenvolvimento | Ryzen 5 5600GT | RX 7600 / 32.0.32029.2010 | 11 Pro 26200 | Vulkan | 1,01 s (gravações reais) | 97–100% | 0 nos conjuntos gravados | aprovado |
| | | | | | | | | |
