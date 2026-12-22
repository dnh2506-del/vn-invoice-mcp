Attribute VB_Name = "VnInvRibbon"
Option Explicit

' Pure ASCII + CRLF VBA module for VN Invoice MCP Excel Add-in.
' Compatible with Ribbon customUI14.xml and standalone QAT import.
' Uses VNINV_EXE env var (fallback: vninv.exe on PATH). Zero hardcoded personal paths.

#If VBA7 Then
    Private Declare PtrSafe Function MessageBoxW Lib "user32" ( _
        ByVal hWnd As LongPtr, _
        ByVal lpText As LongPtr, _
        ByVal lpCaption As LongPtr, _
        ByVal uType As Long) As Long
#Else
    Private Declare Function MessageBoxW Lib "user32" ( _
        ByVal hWnd As Long, _
        ByVal lpText As Long, _
        ByVal lpCaption As Long, _
        ByVal uType As Long) As Long
#End If

Private Const MB_OK As Long = 0
Private Const MB_ICONINFORMATION As Long = 64
Private Const MB_ICONEXCLAMATION As Long = 48
Private Const MB_ICONERROR As Long = 16

Private Function VnText(ByVal key As String) As String
    Select Case key
        Case "title"
            VnText = "VN Invoice MCP (Offline)"
        Case "pick_xml_dir"
            VnText = "Chon thu muc hoa don XML"
        Case "pick_excel_file"
            VnText = "Chon file bang ke Excel/CSV"
        Case "pick_review_file"
            VnText = "Chon file recon_report.xlsx da duyet Vang"
        Case "pick_out_dir"
            VnText = "Chon thu muc xuat bao cao"
        Case "err_no_result"
            VnText = "Kh" & ChrW(244) & "ng nh" & ChrW(7853) & "n " & ChrW(273) & ChrW(432) & ChrW(7907) & "c file k" & ChrW(7871) & "t qu" & ChrW(7843) & " job_result.json t" & ChrW(7915) & " vninv."
        Case "err_run_failed"
            VnText = "Kh" & ChrW(244) & "ng th" & ChrW(7875) & " th" & ChrW(7921) & "c thi vninv. Ki" & ChrW(7875) & "m tra VNINV_EXE ho" & ChrW(7863) & "c PATH."
        Case "err_open_failed"
            VnText = "Kh" & ChrW(244) & "ng th" & ChrW(7875) & " m" & ChrW(7903) & " file b" & ChrW(225) & "o c" & ChrW(225) & "o Excel."
        Case "ok_done"
            VnText = ChrW(272) & ChrW(227) & " ho" & ChrW(224) & "n t" & ChrW(7845) & "t t" & ChrW(225) & "c v" & ChrW(7909) & "."
        Case "cancelled"
            VnText = ChrW(272) & ChrW(227) & " h" & ChrW(7911) & "y thao t" & ChrW(225) & "c."
        Case Else
            VnText = key
    End Select
End Function

Private Sub ShowMsgW(ByVal text As String, ByVal flags As Long)
    Dim caption As String
    caption = VnText("title")
    MessageBoxW 0, StrPtr(text), StrPtr(caption), flags
End Sub

Private Function GetVnInvExe() As String
    Dim envExe As String
    envExe = Trim$(Environ$("VNINV_EXE"))
    If Len(envExe) > 0 Then
        GetVnInvExe = envExe
    Else
        GetVnInvExe = "vninv.exe"
    End If
End Function

Private Function PadHex4(ByVal value As Long) As String
    Dim h As String
    h = Hex$(value)
    Do While Len(h) < 4
        h = "0" & h
    Loop
    PadHex4 = h
End Function

Private Function EscapeJsonString(ByVal raw As String) As String
    Dim i As Long
    Dim ch As String
    Dim code As Long
    Dim outText As String
    outText = ""
    For i = 1 To Len(raw)
        ch = Mid$(raw, i, 1)
        code = AscW(ch)
        If code < 0 Then code = code + 65536
        If ch = "\" Then
            outText = outText & "\\"
        ElseIf ch = """" Then
            outText = outText & "\"""
        ElseIf code = 8 Then
            outText = outText & "\b"
        ElseIf code = 9 Then
            outText = outText & "\t"
        ElseIf code = 10 Then
            outText = outText & "\n"
        ElseIf code = 12 Then
            outText = outText & "\f"
        ElseIf code = 13 Then
            outText = outText & "\r"
        ElseIf code < 32 Or code > 126 Then
            outText = outText & "\u" & PadHex4(code)
        Else
            outText = outText & ch
        End If
    Next i
    EscapeJsonString = outText
End Function

Private Function HexDigitsToLong(ByVal hex4 As String) As Long
    Dim i As Long
    Dim c As String
    Dim d As Long
    Dim acc As Long
    acc = 0
    For i = 1 To Len(hex4)
        c = UCase$(Mid$(hex4, i, 1))
        If c >= "0" And c <= "9" Then
            d = Asc(c) - Asc("0")
        ElseIf c >= "A" And c <= "F" Then
            d = 10 + (Asc(c) - Asc("A"))
        Else
            HexDigitsToLong = -1
            Exit Function
        End If
        acc = acc * 16 + d
    Next i
    HexDigitsToLong = acc
End Function

Private Function UnescapeJsonString(ByVal raw As String) As String
    Dim i As Long
    Dim length As Long
    Dim ch As String
    Dim nxt As String
    Dim code As Long
    Dim outText As String
    i = 1
    length = Len(raw)
    outText = ""
    Do While i <= length
        ch = Mid$(raw, i, 1)
        If ch = "\" And i < length Then
            nxt = Mid$(raw, i + 1, 1)
            Select Case nxt
                Case "\"
                    outText = outText & "\"
                    i = i + 2
                Case """"
                    outText = outText & """"
                    i = i + 2
                Case "/"
                    outText = outText & "/"
                    i = i + 2
                Case "n"
                    outText = outText & vbLf
                    i = i + 2
                Case "r"
                    outText = outText & vbCr
                    i = i + 2
                Case "t"
                    outText = outText & vbTab
                    i = i + 2
                Case "b"
                    outText = outText & ChrW(8)
                    i = i + 2
                Case "f"
                    outText = outText & ChrW(12)
                    i = i + 2
                Case "u"
                    If i + 5 <= length Then
                        code = HexDigitsToLong(Mid$(raw, i + 2, 4))
                        If code >= 0 Then
                            If code > 32767 Then code = code - 65536
                            outText = outText & ChrW(code)
                            i = i + 6
                        Else
                            outText = outText & nxt
                            i = i + 2
                        End If
                    Else
                        outText = outText & nxt
                        i = i + 2
                    End If
                Case Else
                    outText = outText & nxt
                    i = i + 2
            End Select
        Else
            outText = outText & ch
            i = i + 1
        End If
    Loop
    UnescapeJsonString = outText
End Function

Private Function ReadJsonQuotedAt(ByVal jsonText As String, ByVal startPos As Long) As String
    Dim i As Long
    Dim length As Long
    Dim ch As String
    Dim buf As String
    length = Len(jsonText)
    i = startPos
    Do While i <= length And Mid$(jsonText, i, 1) <> """"
        i = i + 1
    Loop
    If i > length Then
        ReadJsonQuotedAt = ""
        Exit Function
    End If
    i = i + 1
    buf = ""
    Do While i <= length
        ch = Mid$(jsonText, i, 1)
        If ch = "\" And i < length Then
            buf = buf & ch & Mid$(jsonText, i + 1, 1)
            i = i + 2
        ElseIf ch = """" Then
            Exit Do
        Else
            buf = buf & ch
            i = i + 1
        End If
    Loop
    ReadJsonQuotedAt = UnescapeJsonString(buf)
End Function

Private Function ExtractJsonString(ByVal jsonText As String, ByVal keyName As String) As String
    Dim marker As String
    Dim pos As Long
    marker = """" & keyName & """"
    pos = InStr(1, jsonText, marker, vbBinaryCompare)
    If pos = 0 Then
        ExtractJsonString = ""
        Exit Function
    End If
    pos = InStr(pos + Len(marker), jsonText, ":", vbBinaryCompare)
    If pos = 0 Then
        ExtractJsonString = ""
        Exit Function
    End If
    ExtractJsonString = ReadJsonQuotedAt(jsonText, pos + 1)
End Function

Private Function ExtractJsonBool(ByVal jsonText As String, ByVal keyName As String) As Boolean
    Dim marker As String
    Dim pos As Long
    Dim tail As String
    marker = """" & keyName & """"
    pos = InStr(1, jsonText, marker, vbBinaryCompare)
    If pos = 0 Then
        ExtractJsonBool = False
        Exit Function
    End If
    pos = InStr(pos + Len(marker), jsonText, ":", vbBinaryCompare)
    If pos = 0 Then
        ExtractJsonBool = False
        Exit Function
    End If
    tail = LTrim$(Mid$(jsonText, pos + 1, 12))
    ExtractJsonBool = (Left$(LCase$(tail), 4) = "true")
End Function

Private Function ExtractFirstOutputPath(ByVal jsonText As String) As String
    Dim marker As String
    Dim pos As Long
    Dim arrStart As Long
    Dim arrEnd As Long
    Dim slice As String
    marker = """output_paths"""
    pos = InStr(1, jsonText, marker, vbBinaryCompare)
    If pos = 0 Then
        ExtractFirstOutputPath = ""
        Exit Function
    End If
    arrStart = InStr(pos + Len(marker), jsonText, "[", vbBinaryCompare)
    arrEnd = InStr(arrStart + 1, jsonText, "]", vbBinaryCompare)
    If arrStart = 0 Or arrEnd = 0 Then
        ExtractFirstOutputPath = ""
        Exit Function
    End If
    slice = Mid$(jsonText, arrStart + 1, arrEnd - arrStart - 1)
    If InStr(1, slice, """", vbBinaryCompare) = 0 Then
        ExtractFirstOutputPath = ""
        Exit Function
    End If
    ExtractFirstOutputPath = ReadJsonQuotedAt(slice, 1)
End Function

Private Sub WriteUtf8File(ByVal filePath As String, ByVal content As String)
    Dim stm As Object
    Set stm = CreateObject("ADODB.Stream")
    stm.Type = 2
    stm.Charset = "utf-8"
    stm.Open
    stm.WriteText content
    stm.SaveToFile filePath, 2
    stm.Close
End Sub

Private Function ReadUtf8File(ByVal filePath As String) As String
    Dim stm As Object
    Set stm = CreateObject("ADODB.Stream")
    stm.Type = 2
    stm.Charset = "utf-8"
    stm.Open
    stm.LoadFromFile filePath
    ReadUtf8File = stm.ReadText
    stm.Close
End Function

Private Function PickFolder(ByVal titleText As String) As String
    Dim dlg As FileDialog
    Set dlg = Application.FileDialog(msoFileDialogFolderPicker)
    dlg.Title = titleText
    dlg.AllowMultiSelect = False
    If dlg.Show = -1 Then
        PickFolder = dlg.SelectedItems(1)
    Else
        PickFolder = ""
    End If
End Function

Private Function PickFile(ByVal titleText As String, ByVal filterDesc As String, ByVal filterExt As String) As String
    Dim dlg As FileDialog
    Set dlg = Application.FileDialog(msoFileDialogFilePicker)
    dlg.Title = titleText
    dlg.AllowMultiSelect = False
    dlg.Filters.Clear
    dlg.Filters.Add filterDesc, filterExt
    If dlg.Show = -1 Then
        PickFile = dlg.SelectedItems(1)
    Else
        PickFile = ""
    End If
End Function

Private Sub RunVnInvJob(ByVal actionName As String, ByVal jsonPayload As String)
    Dim fso As Object
    Dim shell As Object
    Dim tempRoot As String
    Dim jobDir As String
    Dim reqPath As String
    Dim resPath As String
    Dim cmdLine As String
    Dim exitCode As Long
    Dim resText As String
    Dim isOk As Boolean
    Dim msgVi As String
    Dim outPath As String
    Dim stamp As String

    On Error GoTo Cleanup
    Set fso = CreateObject("Scripting.FileSystemObject")
    Set shell = CreateObject("WScript.Shell")
    Randomize
    stamp = Format$(Now, "yyyymmdd_hhnnss") & "_" & CStr(Int(Rnd * 999999))
    tempRoot = fso.GetSpecialFolder(2)
    jobDir = tempRoot & "\vninv_job_" & stamp
    fso.CreateFolder jobDir
    reqPath = jobDir & "\job_request.json"
    resPath = jobDir & "\job_result.json"

    WriteUtf8File reqPath, jsonPayload
    cmdLine = """" & GetVnInvExe() & """ gui --job-file """ & reqPath & """ --result-file """ & resPath & """"
    exitCode = shell.Run(cmdLine, 0, True)

    If Not fso.FileExists(resPath) Then
        ShowMsgW VnText("err_no_result"), MB_OK Or MB_ICONERROR
        GoTo Cleanup
    End If

    resText = ReadUtf8File(resPath)
    isOk = ExtractJsonBool(resText, "ok")
    msgVi = ExtractJsonString(resText, "message_vi")
    If Len(msgVi) = 0 Then msgVi = VnText("ok_done")
    outPath = ExtractFirstOutputPath(resText)

    If isOk And exitCode = 0 Then
        If Len(outPath) > 0 And LCase$(Right$(outPath, 5)) = ".xlsx" And fso.FileExists(outPath) Then
            Application.Workbooks.Open outPath
        End If
        ShowMsgW msgVi, MB_OK Or MB_ICONINFORMATION
    Else
        ShowMsgW msgVi, MB_OK Or MB_ICONEXCLAMATION
    End If

Cleanup:
    If Err.Number <> 0 Then
        ShowMsgW VnText("err_run_failed") & vbCrLf & Err.Description, MB_OK Or MB_ICONERROR
        Err.Clear
    End If
    On Error Resume Next
    If Not fso Is Nothing Then
        If Len(reqPath) > 0 And fso.FileExists(reqPath) Then fso.DeleteFile reqPath, True
        If Len(resPath) > 0 And fso.FileExists(resPath) Then fso.DeleteFile resPath, True
        If Len(jobDir) > 0 And fso.FolderExists(jobDir) Then fso.DeleteFolder jobDir, True
    End If
    Set shell = Nothing
    Set fso = Nothing
End Sub

Public Sub VnInv_RunReconDialog()
    Dim xmlDir As String
    Dim excelPath As String
    Dim outDir As String
    Dim payload As String
    xmlDir = PickFolder(VnText("pick_xml_dir"))
    If Len(xmlDir) = 0 Then Exit Sub
    excelPath = PickFile(VnText("pick_excel_file"), "Excel / CSV", "*.xlsx;*.xlsm;*.xls;*.csv")
    If Len(excelPath) = 0 Then Exit Sub
    outDir = PickFolder(VnText("pick_out_dir"))
    If Len(outDir) = 0 Then Exit Sub
    payload = "{""schema_version"":""vninv-job-v1"",""action"":""recon""," & _
        """xml_paths"":[""" & EscapeJsonString(xmlDir) & """]," & _
        """excel_path"":""" & EscapeJsonString(excelPath) & """," & _
        """out_dir"":""" & EscapeJsonString(outDir) & """,""review_sheet"":true}"
    RunVnInvJob "recon", payload
End Sub

Public Sub VnInv_RunAuditDialog()
    Dim xmlDir As String
    Dim outDir As String
    Dim payload As String
    xmlDir = PickFolder(VnText("pick_xml_dir"))
    If Len(xmlDir) = 0 Then Exit Sub
    outDir = PickFolder(VnText("pick_out_dir"))
    If Len(outDir) = 0 Then Exit Sub
    payload = "{""schema_version"":""vninv-job-v1"",""action"":""audit""," & _
        """xml_paths"":[""" & EscapeJsonString(xmlDir) & """]," & _
        """out_dir"":""" & EscapeJsonString(outDir) & """,""fail_on"":""never""}"
    RunVnInvJob "audit", payload
End Sub

Public Sub VnInv_RunApplyReviewDialog()
    Dim reportPath As String
    Dim outDir As String
    Dim payload As String
    reportPath = PickFile(VnText("pick_review_file"), "Excel Workbook", "*.xlsx")
    If Len(reportPath) = 0 Then Exit Sub
    outDir = PickFolder(VnText("pick_out_dir"))
    If Len(outDir) = 0 Then Exit Sub
    payload = "{""schema_version"":""vninv-job-v1"",""action"":""apply_review""," & _
        """report_xlsx"":""" & EscapeJsonString(reportPath) & """," & _
        """out_dir"":""" & EscapeJsonString(outDir) & """}"
    RunVnInvJob "apply_review", payload
End Sub

Public Sub VnInv_OpenGui()
    Dim shell As Object
    Dim cmdLine As String
    Set shell = CreateObject("WScript.Shell")
    cmdLine = """" & GetVnInvExe() & """ gui"
    shell.Run cmdLine, 0, False
    Set shell = Nothing
End Sub

Public Sub VnInv_OnRecon(ByVal control As IRibbonControl)
    VnInv_RunReconDialog
End Sub

Public Sub VnInv_OnAudit(ByVal control As IRibbonControl)
    VnInv_RunAuditDialog
End Sub

Public Sub VnInv_OnApplyReview(ByVal control As IRibbonControl)
    VnInv_RunApplyReviewDialog
End Sub

Public Sub VnInv_OnOpenGui(ByVal control As IRibbonControl)
    VnInv_OpenGui
End Sub
