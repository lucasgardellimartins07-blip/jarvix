; Instalador do Jarvix (Inno Setup 6). Não compile direto: use
;   powershell -ExecutionPolicy Bypass -File installer\build_installer.ps1
; que prepara installer\_build\Jarvix e passa as definições abaixo.

#ifndef AppVersion
  #define AppVersion "0.1.0-alpha"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "0.1.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "_build\Jarvix"
#endif
#ifndef OutputDir
  #define OutputDir "_saida"
#endif

[Setup]
; O AppId NUNCA muda: é ele que faz uma versão nova atualizar a instalada.
AppId={{6E4E2B57-6E62-4D0B-9D2F-3A4C1B7A9C11}
AppName=Jarvix
AppVersion={#AppVersion}
AppVerName=Jarvix {#AppVersion}
VersionInfoVersion={#AppVersionNumeric}
VersionInfoProductVersion={#AppVersionNumeric}
VersionInfoTextVersion={#AppVersion}
VersionInfoDescription=Jarvix - assistente de voz offline
AppPublisher=Jarvix
DefaultDirName={autopf}\Jarvix
DefaultGroupName=Jarvix
DisableProgramGroupPage=yes
; Sem administrador por padrão (instala em %LOCALAPPDATA%\Programs\Jarvix);
; o usuário pode escolher instalar para todos.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#OutputDir}
OutputBaseFilename=Jarvix-Setup-{#AppVersion}-x64
SetupIconFile=launcher\jarvix.ico
UninstallDisplayIcon={app}\Jarvix.exe
UninstallDisplayName=Jarvix {#AppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
; Comprime num processo de 64 bits (islzma64.exe): o ISCC é 32 bits e ficava
; sem memória com ~2 GB de entrada.
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
WizardStyle=modern
ShowLanguageDialog=no
; .pyc e cache criados no uso
ExtraDiskSpaceRequired=314572800
; Fecha o Jarvix aberto antes de atualizar/desinstalar (mesmo mutex do jarvix/single_instance.py).
AppMutex=Local\JarvixAssistantSingleInstance
CloseApplications=no
RestartApplications=no

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Messages]
brazilianportuguese.WelcomeLabel2=Este assistente vai instalar o Jarvix {#AppVersion} no seu computador.%n%nO Jarvix é um assistente de voz que funciona sem internet: reconhecimento, palavra de ativação ("Atlas") e voz rodam no próprio PC.%n%nEsta é uma versão Alpha, em desenvolvimento.

[Tasks]
Name: "desktopicon"; Description: "Criar um atalho na área de trabalho"; GroupDescription: "Atalhos:"
Name: "startup"; Description: "Iniciar o Jarvix junto com o Windows"; GroupDescription: "Inicialização:"; Flags: unchecked

[Files]
; Programa: substituído a cada versão.
Source: "{#SourceDir}\Jarvix.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#SourceDir}\licencas\*"; DestDir: "{app}\licencas"; Flags: ignoreversion recursesubdirs createallsubdirs
; Modelos: o nome do arquivo identifica o conteúdo (modelo + quantização), então
; numa atualização só os que ainda não existem são gravados (evita reescrever ~1 GB).
; A integridade é conferida depois da instalação (app\modelos.json).
Source: "{#SourceDir}\models\*"; DestDir: "{app}\models"; Flags: onlyifdoesntexist recursesubdirs createallsubdirs

[InstallDelete]
; Atualização: tira o código e o Python antigos antes de copiar os novos
; (sobras de versões anteriores não podem ficar no caminho de importação).
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\runtime"

[Icons]
Name: "{group}\Jarvix"; Filename: "{app}\Jarvix.exe"; WorkingDir: "{app}"; Comment: "Assistente de voz offline"
Name: "{group}\Configurar o Jarvix"; Filename: "{app}\Jarvix.exe"; Parameters: "--configurar"; WorkingDir: "{app}"; Comment: "Microfone, palavra de ativação, voz, perfil de desempenho"
Name: "{group}\Diagnóstico do Jarvix"; Filename: "{app}\Jarvix.exe"; Parameters: "--diagnostico"; WorkingDir: "{app}"; Comment: "Hardware, GPU/Vulkan e velocidade"
Name: "{group}\Jarvix (monitor)"; Filename: "{app}\Jarvix.exe"; Parameters: "--monitor"; WorkingDir: "{app}"; Comment: "Mostra o que o Jarvix ouve e faz"
Name: "{group}\Desinstalar o Jarvix"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Jarvix"; Filename: "{app}\Jarvix.exe"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{userstartup}\Jarvix"; Filename: "{app}\Jarvix.exe"; WorkingDir: "{app}"; Tasks: startup

[Run]
Filename: "{app}\Jarvix.exe"; Description: "Iniciar o Jarvix agora"; Flags: postinstall nowait skipifsilent
Filename: "{app}\Jarvix.exe"; Parameters: "--configurar"; Description: "Abrir a configuração (microfone, palavra de ativação, voz)"; Flags: postinstall nowait skipifsilent unchecked

[UninstallDelete]
; Só arquivos do programa criados no uso (.pyc). Os dados do usuário ficam em
; %LOCALAPPDATA%\Jarvix e só são apagados se ele pedir (ver [Code]).
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{commonappdata}\Jarvix\espeak-ng-data"
Type: dirifempty; Name: "{commonappdata}\Jarvix"

[Code]
const
  PF_AVX_INSTRUCTIONS_AVAILABLE = 39;
  PF_AVX2_INSTRUCTIONS_AVAILABLE = 40;
  EVENT_MODIFY_STATE = 2;
  MAX_APP_DIR = 100;

function IsProcessorFeaturePresent(Feature: Cardinal): BOOL;
  external 'IsProcessorFeaturePresent@kernel32.dll stdcall';
function OpenEvent(Access: Cardinal; Inherit: BOOL; Name: String): THandle;
  external 'OpenEventW@kernel32.dll stdcall';
function SetEvent(Handle: THandle): BOOL;
  external 'SetEvent@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

{ Pede para um Jarvix aberto encerrar (o mesmo evento que o assistente de configuração usa). }
procedure RequestJarvixStop();
var
  H: THandle;
  I: Integer;
begin
  H := OpenEvent(EVENT_MODIFY_STATE, False, 'Local\JarvixAssistantStopRequest');
  if H <> 0 then begin
    SetEvent(H);
    CloseHandle(H);
    for I := 1 to 20 do begin
      if not CheckForMutexes('Local\JarvixAssistantSingleInstance') then Break;
      Sleep(500);
    end;
  end;
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not IsProcessorFeaturePresent(PF_AVX_INSTRUCTIONS_AVAILABLE) then begin
    Result := MsgBox('Este processador não tem as instruções AVX.' + #13#10#13#10 +
      'O Jarvix funciona, mas sem uma placa de vídeo compatível cada comando pode levar mais de 10 segundos.' + #13#10#13#10 +
      'Instalar mesmo assim?', mbConfirmation, MB_YESNO) = IDYES;
  end else if not IsProcessorFeaturePresent(PF_AVX2_INSTRUCTIONS_AVAILABLE) then begin
    MsgBox('Este processador não tem AVX2. Sem uma placa de vídeo compatível, os comandos levam cerca de 3 segundos.',
      mbInformation, MB_OK);
  end;
  if Result then RequestJarvixStop();
end;

function LongPathsEnabled(): Boolean;
var
  V: Cardinal;
begin
  Result := RegQueryDWordValue(HKLM, 'SYSTEM\CurrentControlSet\Control\FileSystem', 'LongPathsEnabled', V) and (V = 1);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Dir: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then begin
    Dir := WizardDirValue();
    { As bibliotecas do Python têm arquivos com ~130 caracteres dentro de runtime\Lib\site-packages. }
    if (Length(Dir) > MAX_APP_DIR) and not LongPathsEnabled() then begin
      MsgBox('A pasta escolhida tem ' + IntToStr(Length(Dir)) + ' caracteres. Sem o suporte a caminhos longos do Windows, ' +
        'o limite é ' + IntToStr(MAX_APP_DIR) + '.' + #13#10#13#10 + 'Escolha uma pasta mais curta, por exemplo C:\Jarvix.',
        mbError, MB_OK);
      Result := False;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if CurStep = ssPostInstall then begin
    WizardForm.StatusLabel.Caption := 'Conferindo os modelos instalados...';
    if not Exec(ExpandConstant('{app}\runtime\python.exe'),
                '"' + ExpandConstant('{app}\app\tools\warmup.py') + '" --verificar',
                ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
      MsgBox('A instalação terminou, mas a conferência dos modelos falhou (código ' + IntToStr(Code) + ').' + #13#10 +
        'Rode "Diagnóstico do Jarvix" no menu Iniciar ou reinstale.', mbError, MB_OK);
  end;
end;

function InitializeUninstall(): Boolean;
begin
  RequestJarvixStop();
  Result := True;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data: String;
begin
  if CurUninstallStep = usPostUninstall then begin
    Data := ExpandConstant('{localappdata}\Jarvix');
    if DirExists(Data) and not UninstallSilent() then begin
      if MsgBox('Remover também as suas configurações, logs, perfis de voz e gravações?' + #13#10 + Data + #13#10#13#10 +
        'Escolha "Não" para manter (uma reinstalação vai reaproveitar tudo).',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(Data, True, True, True);
    end;
  end;
end;
