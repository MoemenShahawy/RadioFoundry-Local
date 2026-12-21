Unicode true
Name "RadioFoundry Local 0.3.4"
OutFile "RadioFoundry-Local-Setup-0.3.4-x64.exe"
InstallDir "$LOCALAPPDATA\Programs\RadioFoundry Offline"
RequestExecutionLevel user
SetCompressor /SOLID lzma

!include "MUI2.nsh"
!define MUI_ABORTWARNING
!define MUI_ICON "app.ico"
!define MUI_UNICON "app.ico"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\RadioFoundry Local.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "RadioFoundry Local" Main
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File "RadioFoundry Local.exe"
  File "README.md"
  Delete "$SMPROGRAMS\RadioFoundry Offline.lnk"
  Delete "$INSTDIR\RadioFoundry Offline.exe"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\RadioFoundry Local.lnk" "$INSTDIR\RadioFoundry Local.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RadioFoundryOffline" "DisplayName" "RadioFoundry Local"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RadioFoundryOffline" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RadioFoundryOffline" "DisplayVersion" "0.3.4"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RadioFoundryOffline" "DisplayIcon" "$INSTDIR\RadioFoundry Local.exe"
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\RadioFoundry Local.lnk"
  Delete "$INSTDIR\RadioFoundry Local.exe"
  Delete "$INSTDIR\README.md"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\RadioFoundryOffline"
SectionEnd
