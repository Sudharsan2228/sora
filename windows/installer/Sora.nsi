Unicode True
!include "MUI2.nsh"
!include "LogicLib.nsh"

Name "SORA"
OutFile "${OUTPUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\SORA-WPF"
InstallDirRegKey HKCU "Software\SORA\WPF" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show

!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\SoraWpf"
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "SORA"
    SetShellVarContext current
    SetOutPath "$INSTDIR\app"
    File /r "${STAGE_DIR}\*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateDirectory "$SMPROGRAMS\SORA"
    CreateShortcut "$SMPROGRAMS\SORA\SORA.lnk" "$INSTDIR\app\Sora.Desktop.exe" "--conversation"
    WriteRegStr HKCU "Software\SORA\WPF" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "SORA (WPF)"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\app\Sora.Desktop.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    ReadRegStr $0 HKCU "Software\SORA\WPF" "InstallLocation"
    ${If} $0 != $INSTDIR
        SetErrorLevel 1
        Abort
    ${EndIf}
    RMDir /r "$INSTDIR\app"
    ${If} ${FileExists} "$INSTDIR\app\*"
        SetErrorLevel 1
        Abort
    ${EndIf}
    Delete "$SMPROGRAMS\SORA\SORA.lnk"
    RMDir "$SMPROGRAMS\SORA"
    ReadRegStr $1 HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "SORA WPF"
    ${If} $1 == '"$INSTDIR\app\Sora.Desktop.exe" --autostart'
        DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "SORA WPF"
    ${EndIf}
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
    DeleteRegKey HKCU "Software\SORA\WPF"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
SectionEnd
