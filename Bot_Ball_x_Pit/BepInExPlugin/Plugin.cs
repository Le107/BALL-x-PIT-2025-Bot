using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using BepInEx;
using BepInEx.Unity.IL2CPP;
using Il2CppInterop.Runtime.Injection;
using UnityEngine;
using UnityEngine.EventSystems;

namespace BallXPitBotPlugin
{
    [BepInPlugin("com.user.ballxpit.botbridge", "BallXPit RL Bot Bridge", "1.1.0")]
    public class Plugin : BasePlugin
    {
        public override void Load()
        {
            Log.LogInfo("Загрузка плагина BallXPit RL Bot Bridge v1.1 (Binary Optimized)...");
            ClassInjector.RegisterTypeInIl2Cpp<BotBridgeBehaviour>();
            var go = new GameObject("BallXPitBotBridgeObj");
            UnityEngine.Object.DontDestroyOnLoad(go);
            go.hideFlags = HideFlags.HideAndDontSave;
            go.AddComponent<BotBridgeBehaviour>();
            Log.LogInfo("Плагин успешно запущен! Общая память: BallXPitBotMem");
        }
    }

    public class BotBridgeBehaviour : MonoBehaviour
    {
        public BotBridgeBehaviour(IntPtr ptr) : base(ptr) { }

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Auto)]
        private static extern IntPtr CreateFileMapping(IntPtr hFile, IntPtr lpAttributes, uint flProtect, uint dwMaximumSizeHigh, uint dwMaximumSizeLow, string lpName);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr MapViewOfFile(IntPtr hFileMappingObject, uint dwDesiredAccess, uint dwFileOffsetHigh, uint dwFileOffsetLow, UIntPtr dwNumberOfBytesToMap);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool UnmapViewOfFile(IntPtr lpBaseAddress);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        private IntPtr _hMapFile = IntPtr.Zero;
        private IntPtr _pBuf = IntPtr.Zero;
        private bool _botActive = false;
		private bool _wasOverriding = false;
        private float _cmdMoveX = 0f;
        private float _cmdMoveY = 0f;
        private float _targetTimeScale = 1.0f;
        private int _uiBtnIndex = -1;
        private int _ballPickCursor = 0;
		private bool _movingUpToFive = false;
        private bool _returningToBase = false;
        private bool _isVastVoidLevel = false;
        private bool _justRevived = false;
        private bool _banishModeActive = false;
        private string _lastManualMenuAction = "";
        private float _arenaHalfWidth = 4.50f;
        private float _lastCmdTimestamp = -1f;
        private float _lastCmdTime = 0f;
        private float _nextAutoUiTime = 0f;
        private string _lastPickedItemName = "";
		private string _firstComboBallName = "";
        private readonly byte[] _cardsByteBuf = new byte[360];

        private static string GetCleanItemId(GameObject go)
        {
            if (go == null) return "";
            var sprites = new List<string>();
            try
            {
                // 1. Проверяем стандартные UI Image
                foreach (var img in go.GetComponentsInChildren<UnityEngine.UI.Image>(false))
                {
                    if (img != null && img.sprite != null)
                    {
                        string sName = img.sprite.name;
                        if (!sName.Contains("panel") && !sName.Contains("button") &&
                            !sName.Contains("backing") && !sName.Contains("bar") &&
                            !sName.Contains("grid") && !sName.Contains("frame") &&
                            sName != "x" && sName != "pixel")
                        {
                            if (!sprites.Contains(sName))
                                sprites.Add(sName);
                        }
                    }
                }

                // 2. Если Image не нашёлся — проверяем RawImage (texture.name)
                if (sprites.Count == 0)
                {
                    foreach (var raw in go.GetComponentsInChildren<UnityEngine.UI.RawImage>(false))
                    {
                        if (raw != null && raw.texture != null)
                        {
                            string tName = raw.texture.name;
                            if (!string.IsNullOrEmpty(tName) && !tName.Contains("panel") && !tName.Contains("button"))
                            {
                                if (!sprites.Contains(tName))
                                    sprites.Add(tName);
                            }
                        }
                    }
                }
            }
            catch { }

            // Возвращаем пустую строку вместо go.name ("LevelUpBtn"), если иконка ещё не загрузилась
            return sprites.Count > 0 ? string.Join("+", sprites) : "";
        }

        // Предвыделенные буферы без GC-аллокаций
        private readonly float[] _stateOut = new float[30];
        private readonly float[] _cmdIn = new float[6];
        private readonly List<Vector2> _enemyPositions = new List<Vector2>(64);
        private readonly List<Vector2> _projectileThreats = new List<Vector2>(64);
        private readonly List<Transform> _cachedHazardTransforms = new List<Transform>(32);
        private int _transformScanCounter = 0;
        private bool _cachedHasBallHit = false;
        private int _cachedActiveBallsCount = 0;

        private static readonly BepInEx.Logging.ManualLogSource _scanLog = BepInEx.Logging.Logger.CreateLogSource("BotScan");

        public void Start()
        {
            _hMapFile = CreateFileMapping(new IntPtr(-1), IntPtr.Zero, 0x04, 0, 2048, "BallXPitBotMem");
            if (_hMapFile != IntPtr.Zero)
            {
                _pBuf = MapViewOfFile(_hMapFile, 0xF001F, 0, 0, new UIntPtr(2048));
            }
        }

        public void Update()
        {
            ScanAllButtonsOnF10();
            ScanCombatObjectsOnF9();
            if (_pBuf == IntPtr.Zero) return;
            ReadCommandFromMemory();
            ApplyControl();
            DetectManualMenuClicks();
            WriteStateToMemory();
            ProcessLobbyBridge();
        }

        private static string ExtractAllTextsFromTransform(Transform root)
        {
            if (root == null) return "";
            var parts = new List<string>();
            try
            {
                foreach (var comp in root.GetComponentsInChildren<Component>(false))
                {
                    if (comp == null) continue;
                    var ilType = comp.GetIl2CppType();
                    string tName = ilType.Name;
                    if (tName == "Transform" || tName == "RectTransform" || tName == "CanvasRenderer" || tName == "Image")
                        continue;

                    var prop = ilType.GetProperty("text") ?? ilType.GetProperty("Text");
                    if (prop != null)
                    {
                        var valObj = prop.GetValue(comp, null);
                        if (valObj != null)
                        {
                            string txt = valObj.ToString().Replace("\r", " ").Replace("\n", " ").Trim();
                            if (!string.IsNullOrEmpty(txt) && !parts.Contains(txt))
                            {
                                parts.Add($"{txt} ({tName})");
                            }
                        }
                    }
                }
            }
            catch { }
            return parts.Count > 0 ? string.Join(" | ", parts) : "<без текста>";
        }

        private static string ExtractCardIdentity(GameObject go)
        {
            if (go == null) return "";
            var info = new List<string>();
            try
            {
                string texts = ExtractAllTextsFromTransform(go.transform);
                if (texts != "<без текста>")
                    info.Add($"TXT:[{texts}]");

                foreach (var comp in go.GetComponentsInChildren<Component>(false))
                {
                    if (comp == null) continue;
                    var ilType = comp.GetIl2CppType();
                    string tName = ilType.Name;

                    if (tName == "Image")
                    {
                        var img = comp.TryCast<UnityEngine.UI.Image>();
                        if (img != null && img.sprite != null && !img.sprite.name.Contains("Frame") && !img.sprite.name.Contains("Bg"))
                        {
                            info.Add($"SPR:{img.sprite.name}");
                        }
                    }
                    else if (!tName.StartsWith("TextMesh") && tName != "Transform" && tName != "RectTransform" && tName != "CanvasRenderer" && tName != "CoolButton")
                    {
                        info.Add($"COMP:{tName}");
                        foreach (var prop in ilType.GetProperties())
                        {
                            string pName = prop.Name;
                            if (pName.Contains("Type") || pName.Contains("Upgrade") || pName.Contains("Ball") || pName.Contains("Passive") || pName.Contains("Id") || pName.Contains("Name"))
                            {
                                try
                                {
                                    var val = prop.GetValue(comp, null);
                                    if (val != null) info.Add($"{pName}={val}");
                                }
                                catch { }
                            }
                        }
                    }
                }
            }
            catch { }
            return info.Count > 0 ? string.Join(" | ", info) : "<пусто>";
        }

        private void ScanAllButtonsOnF10()
        {
            try
            {
                if (Input.GetKeyDown(KeyCode.F10))
                {
                    _scanLog.LogInfo("================ [F10] СКАН ВСЕХ КНОПОК И КАРТОЧЕК НА ЭКРАНЕ ================");
                    _scanLog.LogInfo($"GameState={(GameMgr.I != null ? GameMgr.I.CurState.ToString() : "null")} | TimeScale={Time.timeScale:F2} | LevelUpUI={(LevelUpUI.I != null && LevelUpUI.I.gameObject.activeInHierarchy)}");

                    var coolBtns = UnityEngine.Object.FindObjectsOfType<CoolButton>();
                    foreach (var b in coolBtns)
                    {
                        if (b != null && b.gameObject.activeInHierarchy)
                        {
                            string p1 = (b.transform.parent != null) ? b.transform.parent.name : "root";
                            string p2 = (b.transform.parent != null && b.transform.parent.parent != null) ? b.transform.parent.parent.name + "/" : "";
                            string btnInfo = ExtractCardIdentity(b.gameObject);

                            string extraInfo = "";
                            if (b.gameObject.name.StartsWith("LevelUpBtn") && b.transform.parent != null && b.transform.parent.parent != null)
                            {
                                extraInfo = " || PARENT_UI=[" + ExtractAllTextsFromTransform(b.transform.parent.parent) + "]";
                            }

                            _scanLog.LogInfo($"  [CoolButton] {p2}{p1} -> {b.gameObject.name} | interact={b.IsInteractable()} | INFO=[{btnInfo}]{extraInfo}");
                        }
                    }

                    if (LevelUpUI.I != null && LevelUpUI.I.gameObject.activeInHierarchy)
                    {
                        var lui = LevelUpUI.I;
                        _scanLog.LogInfo("  --- [ВСЁ СОДЕРЖИМОЕ LevelUpUI] ---");
                        _scanLog.LogInfo($"  LevelUpUI AllTexts: {ExtractAllTextsFromTransform(lui.transform)}");

                        if (lui.PanelFuser != null && lui.PanelFuser.gameObject.activeInHierarchy)
                        {
                            _scanLog.LogInfo("  --- [Р/С/Р PanelFuser АКТИВНА] ---");
                            if (lui.BtnFuserEvolution != null && lui.BtnFuserEvolution.gameObject.activeInHierarchy)
                                _scanLog.LogInfo($"    [Р/С/Р - Развитие] avail={lui.BtnFuserEvolution.IsAvailable} | INFO=[{ExtractCardIdentity(lui.BtnFuserEvolution.gameObject)}]");
                            if (lui.BtnFuserCombo != null && lui.BtnFuserCombo.gameObject.activeInHierarchy)
                                _scanLog.LogInfo($"    [Р/С/Р - Слияние] avail={lui.BtnFuserCombo.IsAvailable} | INFO=[{ExtractCardIdentity(lui.BtnFuserCombo.gameObject)}]");
                            if (lui.BtnFuserFreeUpgrades != null && lui.BtnFuserFreeUpgrades.gameObject.activeInHierarchy)
                                _scanLog.LogInfo($"    [Р/С/Р - Расщепление] avail={lui.BtnFuserFreeUpgrades.IsAvailable} | INFO=[{ExtractCardIdentity(lui.BtnFuserFreeUpgrades.gameObject)}]");
                        }

                        if (lui.ComboSelectItems != null)
                        {
                            foreach (var item in lui.ComboSelectItems)
                            {
                                if (item != null && item.gameObject.activeInHierarchy)
                                    _scanLog.LogInfo($"    [ComboItem] {item.gameObject.name} | sel={item.IsSelected} | INFO=[{ExtractCardIdentity(item.gameObject)}]");
                            }
                        }

                        if (lui.EvoSelectBtns != null)
                        {
                            foreach (var evo in lui.EvoSelectBtns)
                            {
                                if (evo != null && evo.gameObject.activeInHierarchy)
                                    _scanLog.LogInfo($"    [EvoItem] {evo.gameObject.name} | INFO=[{ExtractCardIdentity(evo.gameObject)}]");
                            }
                        }
                    }
					
                    // Вывод всех активных кнопок и текстов на базе (для auto_lobby.py)
                    _scanLog.LogInfo("--- АКТИВНЫЕ ТЕКСТЫ НА ЭКРАНЕ ---");
                    var tmpObjs = UnityEngine.Object.FindObjectsOfType(Il2CppInterop.Runtime.Il2CppType.Of<TMPro.TextMeshProUGUI>());
                    foreach (var obj in tmpObjs)
                    {
                        var t = obj.TryCast<TMPro.TextMeshProUGUI>();
                        if (t == null || !t.gameObject.activeInHierarchy || string.IsNullOrEmpty(t.text)) continue;
                        string pName = (t.transform.parent != null) ? t.transform.parent.name : "";
                        _scanLog.LogInfo($"  [TMP] {pName}/{t.gameObject.name} = '{t.text.Replace("\n", " ")}'");
                    }
					
                    // Вывод точной сетки 22 героев на экране выбора уровня (по рядам сверху вниз, слева направо)
                    var lvlIcons = new List<CoolButton>();
                    foreach (var b in UnityEngine.Object.FindObjectsOfType<CoolButton>())
                    {
                        if (b != null && b.gameObject.activeInHierarchy &&
                            b.transform.parent != null && b.transform.parent.name == "WrapperChars" &&
                            b.gameObject.name.StartsWith("LevelCharItem"))
                        {
                            lvlIcons.Add(b);
                        }
                    }

                    if (lvlIcons.Count > 0)
                    {
                        lvlIcons.Sort((a, b) =>
                        {
                            float dy = b.transform.position.y - a.transform.position.y;
                            if (Mathf.Abs(dy) > 0.15f) return dy > 0 ? 1 : -1;
                            return a.transform.position.x.CompareTo(b.transform.position.x);
                        });

                        _scanLog.LogInfo("=== СЕТКА ГЕРОЕВ НА ЭКРАНЕ УРОВНЯ (СВЕРХУ ВНИЗ, СЛЕВА НАПРАВО) ===");
                        for (int i = 0; i < lvlIcons.Count; i++)
                        {
                            string spr = "?";
                            bool chk = false;
                            foreach (var img in lvlIcons[i].GetComponentsInChildren<UnityEngine.UI.Image>(true))
                            {
                                if (img == null || !img.gameObject.activeInHierarchy || img.sprite == null) continue;
                                if (img.sprite.name.StartsWith("char_icons_small_")) spr = img.sprite.name;
                                else if (img.sprite.name == "icon_check") chk = true;
                            }
                            Vector3 p = lvlIcons[i].transform.position;
                            _scanLog.LogInfo($"  Позиция #{i + 1:D2} (pos={p.x:F1}, {p.y:F1}) -> {spr} | галочка={(chk ? "ДА (1)" : "НЕТ (0)")}");
                        }
                    }

                    _scanLog.LogInfo("===========================================================================");
                }
            }
            catch (Exception ex)
            {
                _scanLog.LogError($"[F10 ERR] {ex.Message}");
            }
        }

        private void ScanCombatObjectsOnF9()
        {
            try
            {
                if (Input.GetKeyDown(KeyCode.F9))
                {
                    _scanLog.LogInfo("================ [F9] СКАН ОПАСНОСТЕЙ И СНАРЯДОВ НА АРЕНЕ ================");
                    if (Player.I != null)
                        _scanLog.LogInfo($"Player pos: ({Player.I.transform.position.x:F2}, {Player.I.transform.position.y:F2})");

                    // Инспектируем первого живого врага: выводим его компоненты и свойства (HP / урон)
                    var enemies = UnityEngine.Object.FindObjectsOfType<EnemyMeshController>();
                    _scanLog.LogInfo($"Всего EnemyMeshController: {enemies.Length}");
                    foreach (var en in enemies)
                    {
                        if (en == null || !en.gameObject.activeInHierarchy) continue;
                        _scanLog.LogInfo($"  [Enemy] {en.gameObject.name} | pos=({en.transform.position.x:F2}, {en.transform.position.y:F2})");
                        foreach (var comp in en.GetComponentsInChildren<Component>(false))
                        {
                            if (comp == null) continue;
                            var ilType = comp.GetIl2CppType();
                            string tName = ilType.Name;
                            if (tName == "Transform" || tName == "MeshFilter" || tName == "MeshRenderer") continue;
                            _scanLog.LogInfo($"    [Comp] {tName}");
                            foreach (var prop in ilType.GetProperties())
                            {
                                try
                                {
                                    string pName = prop.Name.ToLower();
                                    if (pName.Contains("hp") || pName.Contains("health") || pName.Contains("dmg") || pName.Contains("damage") || pName.Contains("life"))
                                    {
                                        var val = prop.GetValue(comp, null);
                                        _scanLog.LogInfo($"      Prop {prop.Name} = {val}");
                                    }
                                }
                                catch { }
                            }
                            foreach (var fld in ilType.GetFields())
                            {
                                try
                                {
                                    string fName = fld.Name.ToLower();
                                    if (fName.Contains("hp") || fName.Contains("health") || fName.Contains("dmg") || fName.Contains("damage") || fName.Contains("life"))
                                    {
                                        var val = fld.GetValue(comp);
                                        _scanLog.LogInfo($"      Field {fld.Name} = {val}");
                                    }
                                }
                                catch { }
                            }
                        }
                        break; // Инспектируем только одного врага, чтобы не засорять лог
                    }

                    var allTransforms = UnityEngine.Object.FindObjectsOfType<Transform>();
                    foreach (var tr in allTransforms)
                    {
                        if (tr == null || !tr.gameObject.activeInHierarchy) continue;
                        Vector3 p = tr.position;
                        if (Mathf.Abs(p.x) > 8.5f || p.y < -11.0f || p.y > 12.0f) continue;

                        string n = tr.gameObject.name;
                        string nl = n.ToLower();
                        bool nearPlayer = Player.I != null && Vector2.Distance(
                            new Vector2(p.x, p.y),
                            new Vector2(Player.I.transform.position.x, Player.I.transform.position.y)) < 6.0f;

                        if (nearPlayer || nl.Contains("yeti") || nl.Contains("queen") || nl.Contains("ice") ||
                            nl.Contains("proj") || nl.Contains("warn") || nl.Contains("zone") || nl.Contains("wave") ||
                            nl.Contains("bullet") || nl.Contains("spike") || nl.Contains("hazard") || nl.Contains("attack") ||
                            nl.Contains("fire") || nl.Contains("arrow") || nl.Contains("dmg") || nl.Contains("damage") || nl.Contains("text") || nl.Contains("num"))
                        {
                            string pName = (tr.parent != null) ? tr.parent.name + "/" : "";
                            _scanLog.LogInfo($"  [Obj] {pName}{n} | pos=({p.x:F2}, {p.y:F2}) | scale=({tr.localScale.x:F1}, {tr.localScale.y:F1})");
                        }
                    }
                    _scanLog.LogInfo("============================================================================");
                }
            }
            catch (Exception ex)
            {
                _scanLog.LogError($"[F9 ERR] {ex.Message}");
            }
        }

        private void ReadCommandFromMemory()
        {
            try
            {
                // Читаем 6 float напрямую со смещения 512 байт: [timestamp, active, moveX, moveY, timeScale, uiBtn]
                Marshal.Copy(IntPtr.Add(_pBuf, 512), _cmdIn, 0, 6);
                float ts = _cmdIn[0];
                if (ts > 0f)
                {
                    _botActive = _cmdIn[1] > 0.5f;
                    _cmdMoveX = _cmdIn[2];
                    _cmdMoveY = _cmdIn[3];
                    _targetTimeScale = _cmdIn[4];
                    int requestedBtn = Mathf.RoundToInt(_cmdIn[5]);

                    if (Mathf.Abs(ts - _lastCmdTimestamp) > 0.0001f && requestedBtn >= 0)
                    {
                        _uiBtnIndex = requestedBtn;
                    }
                    _lastCmdTimestamp = ts;
                    _lastCmdTime = Time.unscaledTime;
                }
            }
            catch { }

            if (Time.unscaledTime - _lastCmdTime > 3.0f)
            {
                _botActive = false;
                _targetTimeScale = 1.0f;
                _uiBtnIndex = -1;
            }
        }

        private bool IsHeroCogitator()
        {
            try
            {
                if (Player.I == null) return false;
                string pName = Player.I.gameObject.name;
                if (pName.Contains("Cogitator")) return true;

                foreach (var tr in Player.I.GetComponentsInChildren<Transform>(false))
                {
                    if (tr != null && tr.gameObject.name.Contains("Cogitator"))
                        return true;
                }
            }
            catch { }
            return false;
        }

        private bool IsHeroRadicalAI()
        {
            try
            {
                if (Player.I == null) return false;
                string pName = Player.I.gameObject.name;
                if (pName.Contains("RadicalAI") || pName.Contains("Radical")) return true;

                foreach (var tr in Player.I.GetComponentsInChildren<Transform>(false))
                {
                    if (tr != null && (tr.gameObject.name.Contains("RadicalAI") || tr.gameObject.name.Contains("Radical")))
                        return true;
                }
            }
            catch { }
            return false;
        }
        private bool IsHeroTactician()
        {
            try
            {
                if (Player.I == null) return false;
                string pName = Player.I.gameObject.name;
                if (pName.Contains("Tactician")) return true;

                foreach (var tr in Player.I.GetComponentsInChildren<Transform>(false))
                {
                    if (tr != null && tr.gameObject.name.Contains("Tactician"))
                        return true;
                }
            }
            catch { }
            return false;
        }

        private bool IsVastVoidVictoryEnding()
        {
            if (GameMgr.I == null || GameMgr.I.CurState != GameState.kEndingGame)
                return false;

            float curHp = (InGameUI.I != null) ? InGameUI.I._curDisplayedHealth : 0f;
            if (curHp <= 0.01f)
                return false;

            if (_isVastVoidLevel)
                return true;

            foreach (var tr in UnityEngine.Object.FindObjectsOfType<Transform>())
            {
                if (tr == null || !tr.gameObject.activeInHierarchy) continue;
                string n = tr.gameObject.name.ToLower();
                if (n.Contains("void") || n.Contains("abyss") || n.Contains("moon") || n.Contains("endportal"))
                    return true;
            }
            return false;
        }

        private void ApplyControl()
        {
            if (IsHeroRadicalAI())
            {
                if (_wasOverriding && Player.I != null)
                {
                    Player.I.IsOverridingInput = false;
                    Player.I.InputXOverride = 0f;
                    Player.I.InputYOverride = 0f;
                    _wasOverriding = false;
                }

                // В бою Радикал играет сам, но на экране победы/конца игры нажимаем кнопки меню
                if (GameMgr.I != null && !_returningToBase && Time.unscaledTime >= _nextAutoUiTime)
                {
                    var st = GameMgr.I.CurState;
                    if (st == GameState.kGameOver || st == GameState.kRevive || st == GameState.kFoundBlueprint)
                    {
                        _nextAutoUiTime = Time.unscaledTime + 0.45f;
                        ClickCoolButtonInMemory(-1);
                    }
                }
                return;
            }
			
			if (_botActive && IsVastVoidVictoryEnding())
			{
				try
				{
					if (Player.I != null)
					{
						Vector3 curPos = Player.I.transform.position;
						
						float targetY = _movingUpToFive ? 5.0f : 3.0f;
						Vector3 targetPos = new Vector3(0.0f, targetY, curPos.z);
						
						Vector2 toTarget = new Vector2(targetPos.x - curPos.x, targetPos.y - curPos.y);
						Vector2 dir = (toTarget.sqrMagnitude > 0.001f) ? toTarget.normalized : Vector2.up;

						Player.I.IsOverridingInput = true;
						Player.I.InputXOverride = dir.x;
						Player.I.InputYOverride = dir.y;
						_wasOverriding = true;

						if (toTarget.sqrMagnitude > 0.02f)
						{
							float step = 6.0f * Time.unscaledDeltaTime;
							Player.I.transform.position = Vector3.MoveTowards(curPos, targetPos, step);

							foreach (var tr in Player.I.GetComponentsInChildren<Transform>(false))
							{
								if (tr != null && tr != Player.I.transform && tr.gameObject.name.Contains("CharController"))
								{
									tr.position = Vector3.MoveTowards(tr.position, targetPos, step);
								}
							}
						}
						else
						{
							// Как только дошли до текущей точки — меняем направление на противоположное
							_movingUpToFive = !_movingUpToFive;
						}
					}
				}
				catch { }
				return;
			}

            try
            {
                if (Player.I != null)
                {
                    if (_botActive)
                    {
                        Player.I.IsOverridingInput = true;
                        Player.I.InputXOverride = _cmdMoveX;
                        Player.I.InputYOverride = _cmdMoveY;
                        _wasOverriding = true;
                    }
                    else if (_wasOverriding)
                    {
                        Player.I.IsOverridingInput = false;
                        Player.I.InputXOverride = 0f;
                        Player.I.InputYOverride = 0f;
                        _wasOverriding = false;
                    }
                }
            }
            catch { }

            if (!_botActive)
            {
                return;
            }

            try
            {
                if (Time.unscaledTime >= _nextAutoUiTime)
                {
                    // Если мы на базе (GameMgr.I == null) или уже нажали "Вернуться на базу" — ничего не кликаем
                    if (GameMgr.I == null || _returningToBase)
                    {
                        _uiBtnIndex = -1;
                        return;
                    }

                    bool isNotFighting = (GameMgr.I.CurState != GameState.kPlaying);
                    bool hasOpenMenu = isNotFighting ||
                                       (_uiBtnIndex >= 0) ||
                                       (Time.timeScale <= 0.05f) ||
                                       (LevelUpUI.I != null && LevelUpUI.I.gameObject.activeInHierarchy) ||
                                       (GameOverUI.I != null && GameOverUI.I.gameObject.activeInHierarchy);

                    if (hasOpenMenu)
                    {
                        int idxToClick = _uiBtnIndex;
                        _uiBtnIndex = -1;
                        _nextAutoUiTime = Time.unscaledTime + 0.45f;
                        ClickCoolButtonInMemory(idxToClick);
                    }
                    else
                    {
                        _uiBtnIndex = -1;
                        _nextAutoUiTime = Time.unscaledTime + 0.50f;
                    }
                }
            }
            catch { }
        }

        private static void SimulatePointerClick(GameObject target)
        {
            if (target == null) return;
            var ev = EventSystem.current;
            if (ev != null)
            {
                var ped = new PointerEventData(ev);
                ped.button = PointerEventData.InputButton.Left;
                ExecuteEvents.Execute(target, ped, ExecuteEvents.pointerDownHandler);
                ExecuteEvents.Execute(target, ped, ExecuteEvents.pointerUpHandler);
                ExecuteEvents.Execute(target, ped, ExecuteEvents.pointerClickHandler);
            }
        }

        private void ClickCoolButtonInMemory(int index)
        {
            try
            {
                bool luiActive = (LevelUpUI.I != null && LevelUpUI.I.gameObject.activeInHierarchy);
                var coolBtns = UnityEngine.Object.FindObjectsOfType<CoolButton>();

                // 0. Диалоговые окна ("Башня некроманта" при GameState=kRevive и др.) -> жмём верхнюю кнопку ("Да")
                CoolButton btnNo = null;
                CoolButton btnOk = null;
                var reviveBtns = new List<CoolButton>();

                foreach (var b in coolBtns)
                {
                    if (b == null || !b.gameObject.activeInHierarchy || !b.IsInteractable())
                        continue;

                    string pName = (b.transform.parent != null) ? b.transform.parent.name : "";
                    string gpName = (b.transform.parent != null && b.transform.parent.parent != null) ? b.transform.parent.parent.name : "";

                    if (b.gameObject.name == "BtnNo") btnNo = b;
                    else if (b.gameObject.name == "BtnOk") btnOk = b;
                    else if (gpName == "RowPreview" && pName == "RowBtns")
                        reviveBtns.Add(b);
                }

                if (reviveBtns.Count > 0)
                {
                    reviveBtns.Sort((a, b) => b.transform.position.y.CompareTo(a.transform.position.y));
                    var btnYes = (CoolButton)reviveBtns.ToArray().GetValue(0)!;
                    _justRevived = true;
                    SimulatePointerClick(btnYes.gameObject);
                    btnYes.OnClicked?.Invoke();
                    return;
                }

                if (btnOk != null)
                {
                    SimulatePointerClick(btnOk.gameObject);
                    btnOk.OnClicked?.Invoke();
                    return;
                }

                // 1. Прямая работа с LevelUpUI
                if (luiActive)
                {
                    var lui = LevelUpUI.I;
                    bool isCogitator = IsHeroCogitator();

                    // 1.0. Спецкнопки: Переброс (index == 10) и Сброс/Исключение (index == 11)
                    if (index == 10)
                    {
                        var rerollBtn = FindCoolButton("RowBtns", "BtnReroll", 0);
                        if (rerollBtn != null && rerollBtn.IsInteractable())
                        {
                            _banishModeActive = false;
                            SimulatePointerClick(rerollBtn.gameObject);
                            rerollBtn.OnClicked?.Invoke();
                            return;
                        }
                    }
                    else if (index == 11)
                    {
                        var banishBtn = FindCoolButton("RowBtns", "BtnBanish", 0);
                        if (banishBtn != null && banishBtn.IsInteractable())
                        {
                            _banishModeActive = !_banishModeActive;
                            SimulatePointerClick(banishBtn.gameObject);
                            banishBtn.OnClicked?.Invoke();
                            return;
                        }
                    }
					
                    // 1.1. Окно Р/С/Р
                    if (!isCogitator && lui.PanelFuser != null && lui.PanelFuser.gameObject.activeInHierarchy)
                    {
                        if (lui.BtnFuserEvolution != null && lui.BtnFuserEvolution.gameObject.activeInHierarchy && lui.BtnFuserEvolution.IsAvailable)
                        {
                            lui.BtnFuserEvolution.OnClicked();
                            return;
                        }

                        bool fissionGivesGold = false;
                        if (lui.BtnFuserFreeUpgrades != null && lui.BtnFuserFreeUpgrades.gameObject.activeInHierarchy)
                        {
                            string fissionTxt = ExtractAllTextsFromTransform(lui.BtnFuserFreeUpgrades.gameObject.transform);
                            var matches = System.Text.RegularExpressions.Regex.Matches(fissionTxt, @"\d+");
                            foreach (System.Text.RegularExpressions.Match m in matches)
                            {
                                if (int.TryParse(m.Value, out int num) && num >= 25)
                                {
                                    fissionGivesGold = true;
                                    break;
                                }
                            }
                        }

                        if (!fissionGivesGold && lui.BtnFuserFreeUpgrades != null && lui.BtnFuserFreeUpgrades.gameObject.activeInHierarchy && lui.BtnFuserFreeUpgrades.IsAvailable)
                        {
                            lui.BtnFuserFreeUpgrades.OnClicked();
                            return;
                        }

                        if (lui.BtnFuserCombo != null && lui.BtnFuserCombo.gameObject.activeInHierarchy && lui.BtnFuserCombo.IsAvailable)
                        {
                            lui.BtnFuserCombo.OnClicked();
                            return;
                        }

                        if (lui.BtnFuserFreeUpgrades != null && lui.BtnFuserFreeUpgrades.gameObject.activeInHierarchy && lui.BtnFuserFreeUpgrades.IsAvailable)
                        {
                            lui.BtnFuserFreeUpgrades.OnClicked();
                            return;
                        }
                    }

                    // 1.2. Экран слияния шаров (только по команде от Python, когда index >= 0)
                    if (index >= 0 && lui.ComboSelectItems != null)
                    {
                        var validComboItems = new List<ComboSelectItem>();
                        ComboSelectItem alreadySelected = null;
                        int selectedCount = 0;

                        foreach (var item in lui.ComboSelectItems)
                        {
                            if (item != null && item.gameObject.activeInHierarchy && item.Btn != null && item.Btn.IsInteractable())
                            {
                                validComboItems.Add(item);
                                if (item.IsSelected)
                                {
                                    selectedCount++;
                                    alreadySelected = item;
                                }
                            }
                        }

                        if (validComboItems.Count >= 2)
                        {
                            // Сортируем слева направо, чтобы индексы 0..N совпадали с Python
                            validComboItems.Sort((a, b) => a.transform.position.x.CompareTo(b.transform.position.x));

                            if (selectedCount == 0)
                            {
                                _firstComboBallName = "";
                                int pickIdx = (index >= 0 && index < validComboItems.Count) ? index : 0;
                                var firstItem = validComboItems[pickIdx];
                                _firstComboBallName = GetCleanItemId(firstItem.gameObject);
                                firstItem.OnClicked();
                                return;
                            }
                            else if (selectedCount == 1)
                            {
                                string firstBall = !string.IsNullOrEmpty(_firstComboBallName)
                                    ? _firstComboBallName
                                    : (alreadySelected != null ? GetCleanItemId(alreadySelected.gameObject) : "");

                                // Ищем второй шар по переданному индексу, строго ДРУГОГО типа (!= firstBall)
                                ComboSelectItem secondItem = null;
                                if (index >= 0 && index < validComboItems.Count && !validComboItems[index].IsSelected)
                                {
                                    string candName = GetCleanItemId(validComboItems[index].gameObject);
                                    if (string.IsNullOrEmpty(firstBall) || candName != firstBall)
                                        secondItem = validComboItems[index];
                                }

                                if (secondItem == null)
                                {
                                    foreach (var item in validComboItems)
                                    {
                                        if (item.IsSelected) continue;
                                        string candName = GetCleanItemId(item.gameObject);
                                        if (string.IsNullOrEmpty(firstBall) || candName != firstBall)
                                        {
                                            secondItem = item;
                                            break;
                                        }
                                    }
                                }

                                if (secondItem != null)
                                {
                                    string secondBall = GetCleanItemId(secondItem.gameObject);
                                    string pairKey = string.CompareOrdinal(firstBall, secondBall) <= 0
                                        ? $"{firstBall}+{secondBall}"
                                        : $"{secondBall}+{firstBall}";

                                    _lastPickedItemName = "combo:" + pairKey;
                                    _firstComboBallName = "";
                                    secondItem.OnClicked();
                                    return;
                                }
                                else
                                {
                                    // Если в списке остались только одинаковые шары — закрываем окно слияния (BtnClose)
                                    foreach (var b in coolBtns)
                                    {
                                        if (b != null && b.gameObject.activeInHierarchy && b.IsInteractable() && b.gameObject.name == "BtnClose")
                                        {
                                            SimulatePointerClick(b.gameObject);
                                            b.OnClicked?.Invoke();
                                            return;
                                        }
                                    }
                                }
                            }
                            else
                            {
                                // Выбраны оба шара — нажимаем "Соединить!" (BtnContinue)
                                foreach (var b in coolBtns)
                                {
                                    if (b != null && b.gameObject.activeInHierarchy && b.IsInteractable() && b.transform.parent != null)
                                    {
                                        string pName = b.transform.parent.name;
                                        string gpName = (b.transform.parent.parent != null) ? b.transform.parent.parent.name : "";

                                        if (gpName == "WrapperContents" && pName == "RowBtns" && b.gameObject.name == "BtnContinue")
                                        {
                                            SimulatePointerClick(b.gameObject);
                                            return;
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // 1.3. Экран Развития (Evolution) — только по команде от Python (index >= 0)
                    if (index >= 0 && lui.EvoSelectBtns != null)
                    {
                        var activeEvos = new List<EvoSelectBtn>();
                        foreach (var evoBtn in lui.EvoSelectBtns)
                        {
                            if (evoBtn != null && evoBtn.gameObject.activeInHierarchy)
                                activeEvos.Add(evoBtn);
                        }
                        activeEvos.Sort((a, b) => a.transform.position.x.CompareTo(b.transform.position.x));
                        if (activeEvos.Count > 0)
                        {
                            int eIdx = Mathf.Clamp(index, 0, activeEvos.Count - 1);
                            var chosenEvo = activeEvos[eIdx];
                            _lastPickedItemName = "evo:" + GetCleanItemId(chosenEvo.gameObject);
                            SimulatePointerClick(chosenEvo.gameObject);
                            lui.SelectEvo(chosenEvo);
                        }
                    }

                    if (lui.BtnTouchSelectEvo != null && lui.BtnTouchSelectEvo.gameObject.activeInHierarchy && lui.BtnTouchSelectEvo.IsInteractable())
                    {
                        SimulatePointerClick(lui.BtnTouchSelectEvo.gameObject);
                        lui.BtnTouchSelectEvo.OnClicked?.Invoke();
                        lui.OnEvoVoteClicked();
                        return;
                    }

                    // 1.4. Кнопки "Отлично!" (WrapperContents/RowBtns -> BtnContinue) и "Продолжить" (WrapperStats/RowBtns -> BtnStatsContinue)
                    bool hasLevelUpCardsOnScreen = false;
                    foreach (var cb in coolBtns)
                    {
                        if (cb != null && cb.gameObject.activeInHierarchy &&
                            cb.transform.parent != null && cb.transform.parent.name == "UpgradeList" &&
                            cb.gameObject.name.StartsWith("LevelUpBtn"))
                        {
                            hasLevelUpCardsOnScreen = true;
                            break;
                        }
                    }

                    if (!hasLevelUpCardsOnScreen)
                    {
                        foreach (var b in coolBtns)
                        {
                            if (b != null && b.gameObject.activeInHierarchy && b.IsInteractable() && b.transform.parent != null)
                            {
                                string pName = b.transform.parent.name;
                                string gpName = (b.transform.parent.parent != null) ? b.transform.parent.parent.name : "";

                                bool isAwesomeBtn = (gpName == "WrapperContents" && pName == "RowBtns" && b.gameObject.name == "BtnContinue");
                                bool isStatsContinueBtn = (gpName == "WrapperStats" && pName == "RowBtns" && b.gameObject.name == "BtnStatsContinue");

                                if (isAwesomeBtn || isStatsContinueBtn)
                                {
                                    SimulatePointerClick(b.gameObject);
                                    b.OnClicked?.Invoke();
                                    return;
                                }
                            }
                        }
                    }

                    // 1.5. Выбор карточки улучшений (UpgradeList -> LevelUpBtn)
                    if (!isCogitator)
                    {
                        var cards = new List<CoolButton>();
                        foreach (var b in coolBtns)
                        {
                            if (b != null && b.gameObject.activeInHierarchy && b.IsInteractable() &&
                                b.transform.parent != null && b.transform.parent.name == "UpgradeList" &&
                                b.gameObject.name.StartsWith("LevelUpBtn"))
                            {
                                cards.Add(b);
                            }
                        }

                        if (index >= 0 && cards.Count > 0)
                        {
                            cards.Sort((a, b) => a.transform.position.x.CompareTo(b.transform.position.x));

                            int cIdx = Mathf.Clamp(index, 0, cards.Count - 1);
                            _ballPickCursor++;
                            var chosenCard = cards[cIdx];
                            string cardId = GetCleanItemId(chosenCard.gameObject);
                            _lastPickedItemName = _banishModeActive ? ("banished:" + cardId) : cardId;
                            _banishModeActive = false;

                            SimulatePointerClick(chosenCard.gameObject);
                            return;
                        }
                    }

                    // 1.6. Резервное закрытие окна "Новый уровень!" (только если на экране НЕТ карточек выбора!)
                    if (!isCogitator && !hasLevelUpCardsOnScreen &&
                        (lui.PanelFuser == null || !lui.PanelFuser.gameObject.activeInHierarchy))
                    {
                        lui.OnContinueClicked();
                        return;
                    }

					// 1.7. Окно найденного чертежа в середине боя (GameState.kFoundBlueprint -> Backing/RowBtns -> BtnBase)
					if (GameMgr.I != null && GameMgr.I.CurState == GameState.kFoundBlueprint)
					{
						foreach (var b in coolBtns)
						{
							if (b != null && b.gameObject.activeInHierarchy && b.IsInteractable() && b.transform.parent != null)
							{
								string pName = b.transform.parent.name;
								string gpName = (b.transform.parent.parent != null) ? b.transform.parent.parent.name : "";

								if (gpName == "Backing" && pName == "RowBtns" && b.gameObject.name == "BtnBase")
								{
									SimulatePointerClick(b.gameObject);
									b.OnClicked?.Invoke();
									return;
								}
							}
						}
					}
                }

                // 2. Экран победы / конца игры (kGameOver)
                CoolButton btnGood = null;
                CoolButton btnHarvest = null;
                CoolButton btnEndless = null;
                CoolButton btnBase = null;

                foreach (var b in coolBtns)
                {
                    if (b == null || !b.gameObject.activeInHierarchy || !b.IsInteractable())
                        continue;

                    string pName = (b.transform.parent != null) ? b.transform.parent.name : "";
                    string gpName = (b.transform.parent != null && b.transform.parent.parent != null) ? b.transform.parent.parent.name : "";

                    if (gpName == "Backing" && pName == "RowBtns" && b.gameObject.name == "BtnContinue")
                    {
                        btnGood = b;
                    }
                    else if (gpName == "WrapperHarvest" && pName == "HarvestOptions" && b.gameObject.name.StartsWith("HarvestUpgradeBtn"))
                    {
                        if (btnHarvest == null) btnHarvest = b;
                    }
                    else if (pName == "RowBtns")
                    {
                        if (b.gameObject.name == "BtnEndless") btnEndless = b;
                        else if (b.gameObject.name == "BtnBase") btnBase = b;
                    }
                }

                // 2.1. Сначала нажимаем "Хорошо" (Backing/RowBtns -> BtnContinue)
                if (btnGood != null)
                {
                    SimulatePointerClick(btnGood.gameObject);
                    btnGood.OnClicked?.Invoke();
                    return;
                }

                // 2.2. Если появилось окно наград (WrapperHarvest/HarvestOptions -> HarvestUpgradeBtn)
                if (btnHarvest != null)
                {
                    SimulatePointerClick(btnHarvest.gameObject);
                    btnHarvest.OnClicked?.Invoke();
                    return;
                }

                // 2.3. Затем нажимаем "Продолжить задание" (BtnEndless), если это победа
                if (btnEndless != null)
                {
                    SimulatePointerClick(btnEndless.gameObject);
                    btnEndless.OnClicked?.Invoke();
                    return;
                }

				// 2.4. Иначе жмём "Вернуться на базу" (BtnBase) ОДИН раз и блокируем дальнейшие клики
				if (btnBase != null && !_returningToBase)
				{
					_returningToBase = true;
					SimulatePointerClick(btnBase.gameObject);
					_nextAutoUiTime = Time.unscaledTime + 3.0f;
					return;
				}

                if (GameOverUI.I != null && GameOverUI.I.gameObject.activeInHierarchy)
                {
                    if (GameOverUI.I.BtnRestart != null && GameOverUI.I.BtnRestart.gameObject.activeInHierarchy && GameOverUI.I.BtnRestart.IsInteractable())
                    {
                        GameOverUI.I.OnRestartClicked();
                        return;
                    }
                }
            }
            catch { }
        }

        private void WriteStateToMemory()
        {
            try
            {
                int stateCode = 3;
                if (GameMgr.I == null)
                {
                    _returningToBase = false;
                }
                else
                {
                    var st = GameMgr.I.CurState;
                    if (st == GameState.kPlaying)
                    {
                        _returningToBase = false;
                    }

                    bool isLevelUpOpen = (LevelUpUI.I != null && LevelUpUI.I.gameObject.activeInHierarchy);
                    if (st == GameState.kGameOver) stateCode = 2;
                    else if (st == GameState.kPlaying && Time.timeScale > 0.05f && !isLevelUpOpen) stateCode = 0;
                    else stateCode = 1;
                }
				
                if (IsHeroRadicalAI())
                {
                    stateCode = 3;
                }

                // На базе / в меню не сканируем врагов и объекты — сразу пишем stateCode = 3
                if (stateCode == 3)
                {
                    _stateOut[0] = 3f;
                    Marshal.Copy(_stateOut, 0, _pBuf, 1);
                    return;
                }

                float hp = (InGameUI.I != null) ? InGameUI.I._curDisplayedHealth : 0f;
                float maxHp = (UpgradeMgr.I != null) ? UpgradeMgr.I.MaxHealth : 100f;
                float xp = (InGameUI.I != null) ? InGameUI.I._displayedXP : 0f;
                float tgtXp = (UpgradeMgr.I != null) ? UpgradeMgr.I.TgtXP : 100f;

                float px = 0f, py = 0f;
                if (Player.I != null)
                {
                    Vector3 pos = Player.I.transform.position;
                    px = pos.x;
                    py = pos.y;
                }

                // 1. Собираем позиции всех живых врагов на арене
                _enemyPositions.Clear();
                float lowestEnemyX = 0f;
                float lowestEnemyY = 99f;

                var enemies = UnityEngine.Object.FindObjectsOfType<EnemyMeshController>();
                foreach (var en in enemies)
                {
                    if (en == null || !en.gameObject.activeInHierarchy)
                        continue;

                    // Игнорируем союзных миньонов (например, PA_Ally_02_GoldenBull(Clone))
                    string enName = en.gameObject.name;
                    string parentName = (en.transform.parent != null) ? en.transform.parent.name : "";
                    if (enName.Contains("Ally") || parentName.Contains("Ally"))
                        continue;

                    Vector3 ep = en.transform.position;
                    _enemyPositions.Add(new Vector2(ep.x, ep.y));
                    if (ep.y < lowestEnemyY)
                    {
                        lowestEnemyY = ep.y;
                        lowestEnemyX = ep.x;
                    }
                }
								
                int enemyCount = _enemyPositions.Count;
                _enemyPositions.Sort((a, b) =>
                {
                    float da = (a.x - px) * (a.x - px) + (a.y - py) * (a.y - py);
                    float db = (b.x - px) * (b.x - px) + (b.y - py) * (b.y - py);
                    return da.CompareTo(db);
                });

                float e1x = 99f, e1y = 99f, e2x = 99f, e2y = 99f, e3x = 99f, e3y = 99f;
                if (_enemyPositions.Count > 0) { var e = _enemyPositions[0]; e1x = e.x - px; e1y = e.y - py; }
                if (_enemyPositions.Count > 1) { var e = _enemyPositions[1]; e2x = e.x - px; e2y = e.y - py; }
                if (_enemyPositions.Count > 2) { var e = _enemyPositions[2]; e3x = e.x - px; e3y = e.y - py; }

                // 2. Собираем угрозы от стрел, ледяной змейки, щитов, лучей лазеров и кэшированных Transform-угроз
                _projectileThreats.Clear();

                var arrows = UnityEngine.Object.FindObjectsOfType<ArrowObj>();
                foreach (var arr in arrows)
                {
                    if (arr != null && arr.gameObject.activeInHierarchy)
                    {
                        Vector3 ap = arr.transform.position;
                        _projectileThreats.Add(new Vector2(ap.x, ap.y));
                    }
                }

                var iceShields = UnityEngine.Object.FindObjectsOfType<GridPieceObjYetiQueenShield>();
                foreach (var sh in iceShields)
                {
                    if (sh != null && sh.gameObject.activeInHierarchy)
                    {
                        Vector3 sp = sh.transform.position;
                        _projectileThreats.Add(new Vector2(sp.x, sp.y));
                    }
                }

                var gridPieces = UnityEngine.Object.FindObjectsOfType<GridPieceObj>();
                foreach (var gpObj in gridPieces)
                {
                    if (gpObj == null || !gpObj.gameObject.activeInHierarchy)
                        continue;

                    string gName = gpObj.gameObject.name.ToLower();
                    if (gName.Contains("punch") || gName.Contains("hand") || gName.Contains("fist") ||
                        gName.Contains("shroomcannon") || gName.Contains("cannon") ||
                        gName.Contains("warn") || gName.Contains("telegraph") || gName.Contains("zone"))
                    {
                        Vector3 gpPos = gpObj.transform.position;
                        _projectileThreats.Add(new Vector2(gpPos.x, gpPos.y));
                    }
                }

                var lasers = UnityEngine.Object.FindObjectsOfType<EnemyLaserObj>();
                foreach (var lz in lasers)
                {
                    if (lz != null && lz.gameObject.activeInHierarchy)
                    {
                        Vector3 start = lz.transform.position;
                        Vector3 dir = lz.AimDir;
                        Vector2 dir2D = new Vector2(dir.x, dir.y);
                        if (dir2D.sqrMagnitude > 0.001f)
                        {
                            dir2D.Normalize();
                            float len = (lz.Length > 1f) ? lz.Length : 22f;
                            Vector2 toPlayer = new Vector2(px - start.x, py - start.y);
                            float proj = Mathf.Clamp(Vector2.Dot(toPlayer, dir2D), 0f, len);
                            Vector2 closestPointOnBeam = new Vector2(start.x, start.y) + dir2D * proj;

                            Vector2 diff = closestPointOnBeam - new Vector2(px, py);
                            if (diff.sqrMagnitude < 0.12f)
                            {
                                Vector2 perp = new Vector2(-dir2D.y, dir2D.x);
                                float side = (px > 0f) ? 1f : -1f;
                                closestPointOnBeam += perp * (0.4f * side);
                            }

                            _projectileThreats.Add(closestPointOnBeam);
                        }
                    }
                }

                // Сканируем все Transform сцены раз в 3 кадра, а между ними обновляем позиции из кэша
                _transformScanCounter++;
                if (_transformScanCounter >= 3)
                {
                    _transformScanCounter = 0;
                    _cachedHazardTransforms.Clear();
                    _cachedHasBallHit = false;
                    _cachedActiveBallsCount = 0;

                    var allTransforms = UnityEngine.Object.FindObjectsOfType<Transform>();
                    foreach (var tr in allTransforms)
                    {
                        if (tr == null || !tr.gameObject.activeInHierarchy)
                            continue;

                        string objName = tr.gameObject.name;
                        if (objName.StartsWith("Ball(Clone)") || objName.Contains("Ball GFX"))
                        {
                            _cachedActiveBallsCount++;
                            continue;
                        }
                        if (objName.StartsWith("NumberSprite") && tr.localScale.x > 0.05f &&
                            Mathf.Abs(tr.position.x) < 8.5f && tr.position.y > -10.5f && tr.position.y < 11.5f)
                        {
                            _cachedHasBallHit = true;
                            continue;
                        }

						if (objName.StartsWith("Danger area rect") ||
							objName.StartsWith("Danger area circle(") ||
							objName.StartsWith("Laser Warning") ||
							objName.StartsWith("EnemyFalling trail") ||
							objName.StartsWith("BigVenomObj") ||
							objName.StartsWith("VenomObj") ||
							objName.StartsWith("Fireball(") ||
							objName.StartsWith("HolyArrowObj(") ||
							objName.StartsWith("HomingArrowObj(") ||
							objName.StartsWith("Boulder") ||
							objName.StartsWith("Icicle") ||
							objName.StartsWith("FrozenSpike") ||
							objName.StartsWith("Tar") ||
							objName.StartsWith("MoonRock") ||
							objName.StartsWith("HomingRock"))
						{
							_cachedHazardTransforms.Add(tr);
						}
                    }
                }

                for (int i = _cachedHazardTransforms.Count - 1; i >= 0; i--)
                {
                    Transform tr = _cachedHazardTransforms[i];
                    if (tr == null || !tr.gameObject.activeInHierarchy)
                    {
                        _cachedHazardTransforms.RemoveAt(i);
                        continue;
                    }

                    string objName = tr.gameObject.name;
                    if (objName.StartsWith("Danger area rect"))
                    {
                        Vector3 center3 = tr.position;
                        Vector2 center = new Vector2(center3.x, center3.y);
                        Vector3 r3 = tr.right;
                        Vector2 dirRight = new Vector2(r3.x, r3.y);
                        if (dirRight.sqrMagnitude < 0.001f) dirRight = Vector2.right;
                        else dirRight.Normalize();

                        Vector2 dirUp = new Vector2(-dirRight.y, dirRight.x);
                        float halfLen = Mathf.Max(tr.localScale.x * 0.5f, 1.0f);
                        float halfWidth = Mathf.Max(tr.localScale.y * 0.5f, 0.5f);

                        Vector2 rel = new Vector2(px - center.x, py - center.y);
                        float along = Vector2.Dot(rel, dirRight);
                        float perp = Vector2.Dot(rel, dirUp);

                        if (Mathf.Abs(along) <= halfLen + 1.35f && Mathf.Abs(perp) <= halfWidth + 1.35f)
                        {
                            float clampedAlong = Mathf.Clamp(along, -halfLen, halfLen);
                            Vector2 closestOnAxis = center + dirRight * clampedAlong;
                            if (Mathf.Abs(perp) < 0.25f)
                            {
                                float pushSide = (py > -4.0f) ? 1f : -1f;
                                closestOnAxis += dirUp * (0.4f * pushSide);
                            }
                            _projectileThreats.Add(closestOnAxis);
                        }
                    }
                    else if (objName.StartsWith("Laser Warning"))
                    {
                        Transform quad = tr.Find("Quad");
                        if (quad != null && quad.gameObject.activeInHierarchy)
                        {
                            Vector3 center3 = quad.position;
                            Vector2 center = new Vector2(center3.x, center3.y);
                            Vector3 r3 = quad.right;
                            Vector2 dirRight = new Vector2(r3.x, r3.y);
                            if (dirRight.sqrMagnitude < 0.001f) dirRight = Vector2.right;
                            else dirRight.Normalize();

                            Vector2 dirUp = new Vector2(-dirRight.y, dirRight.x);
                            float halfLen = Mathf.Max(quad.localScale.x * 0.5f, 1.0f);

                            Vector2 rel = new Vector2(px - center.x, py - center.y);
                            float along = Vector2.Dot(rel, dirRight);
                            float perp = Vector2.Dot(rel, dirUp);

                            if (Mathf.Abs(along) <= halfLen + 0.5f && Mathf.Abs(perp) <= 2.2f)
                            {
                                float clampedAlong = Mathf.Clamp(along, -halfLen, halfLen);
                                Vector2 closestOnBeam = center + dirRight * clampedAlong;
                                if (Mathf.Abs(perp) < 0.35f)
                                {
                                    float testSide = (Vector2.Dot(new Vector2(-px, 0f), dirUp) >= 0f) ? -1f : 1f;
                                    closestOnBeam += dirUp * (0.45f * testSide);
                                }
                                _projectileThreats.Add(closestOnBeam);
                            }
                        }
                    }
                    else if (objName.StartsWith("Danger area circle("))
                    {
                        Vector2 center = new Vector2(tr.position.x, tr.position.y);
                        float circleScale = Mathf.Max(tr.localScale.x, 1.0f);
                        float dangerRadius = 1.45f * circleScale;

                        Vector2 toPlayer = new Vector2(px - center.x, py - center.y);
                        float dist = toPlayer.magnitude;

                        // Если игрок внутри или близко к красной зоне круга
                        if (dist <= dangerRadius + 0.8f)
                        {
                            // Ставим виртуальную точку угрозы чуть ближе к игроку со стороны центра круга,
                            // чтобы вытолкнуть героя наружу из большого круга (scale=2.0)
                            Vector2 pushDir = (dist > 0.05f) ? (toPlayer / dist) : new Vector2((px > 0f ? -1f : 1f), -0.5f).normalized;
                            float virtualOffset = Mathf.Max(0f, dist - 0.55f);
                            Vector2 threatPoint = center + pushDir * virtualOffset;
                            _projectileThreats.Add(threatPoint);
                        }
                    }
                    else
                    {
                        Vector3 hpPos = tr.position;
                        _projectileThreats.Add(new Vector2(hpPos.x, hpPos.y));
                    }
                }

                _projectileThreats.Sort((a, b) =>
                {
                    float da = (a.x - px) * (a.x - px) + (a.y - py) * (a.y - py);
                    float db = (b.x - px) * (b.x - px) + (b.y - py) * (b.y - py);
                    return da.CompareTo(db);
                });

                float p1x = 99f, p1y = 99f, p2x = 99f, p2y = 99f, p3x = 99f, p3y = 99f, p4x = 99f, p4y = 99f;
                if (_projectileThreats.Count > 0) { var p = _projectileThreats[0]; p1x = p.x - px; p1y = p.y - py; }
                if (_projectileThreats.Count > 1) { var p = _projectileThreats[1]; p2x = p.x - px; p2y = p.y - py; }
                if (_projectileThreats.Count > 2) { var p = _projectileThreats[2]; p3x = p.x - px; p3y = p.y - py; }
                if (_projectileThreats.Count > 3) { var p = _projectileThreats[3]; p4x = p.x - px; p4y = p.y - py; }

                // 3. Ищем самый нижний безопасный самоцвет вплоть до самого дна арены (y = -9.8f)
                float gemDx = 0f, gemDy = 0f;
                float hasGem = 0f;
                float bestScore = float.MaxValue;
                Vector2 bestGemPos = Vector2.zero;
                int pickupCount = 0;

                var pickups = UnityEngine.Object.FindObjectsOfType<PickupObj>();
                foreach (var pk in pickups)
                {
                    if (pk == null || !pk.gameObject.activeInHierarchy)
                        continue;

                    pickupCount++;
                    Vector3 gp = pk.transform.position;
                    if (gp.y < -9.8f)
                        continue;

                    float minEnemyDistSq = 9999f;
                    foreach (var ep in _enemyPositions)
                    {
                        float dSq = (gp.x - ep.x) * (gp.x - ep.x) + (gp.y - ep.y) * (gp.y - ep.y);
                        if (dSq < minEnemyDistSq) minEnemyDistSq = dSq;
                    }
                    foreach (var pr in _projectileThreats)
                    {
                        float dSq = (gp.x - pr.x) * (gp.x - pr.x) + (gp.y - pr.y) * (gp.y - pr.y);
                        if (dSq < minEnemyDistSq) minEnemyDistSq = dSq;
                    }

                    bool inCatchZone = (gp.y >= -9.8f && gp.y <= -6.5f);
                    float dangerRadiusSq = inCatchZone ? 2.25f : 5.5f;
                    float dangerPenalty = (minEnemyDistSq < dangerRadiusSq) ? 100f : 0f;
                    float urgentBonus = inCatchZone ? -60f : 0f;

                    float score = gp.y + urgentBonus + dangerPenalty - (Mathf.Min(Mathf.Sqrt(minEnemyDistSq), 10f) * 0.4f);

                    if (score < bestScore)
                    {
                        bestScore = score;
                        bestGemPos = new Vector2(gp.x, gp.y);
                        hasGem = 1f;
                    }
                }

                if (hasGem > 0.5f)
                {
                    gemDx = bestGemPos.x - px;
                    gemDy = bestGemPos.y - py;
                }

                // Автоматически определяем ширину арены (7, 9 или 11 колонок)
                if (stateCode == 2 || stateCode == 3)
                {
                    _arenaHalfWidth = 4.50f;
                }
                else if (stateCode == 0)
                {
                    float maxAbsX = Mathf.Abs(px);
                    foreach (var ep in _enemyPositions)
                    {
                        if (Mathf.Abs(ep.x) > maxAbsX) maxAbsX = Mathf.Abs(ep.x);
                    }
                    if (hasGem > 0.5f && Mathf.Abs(bestGemPos.x) > maxAbsX)
                    {
                        maxAbsX = Mathf.Abs(bestGemPos.x);
                    }

                    if (maxAbsX > 5.85f) _arenaHalfWidth = 7.06f;
                    else if (maxAbsX > 4.55f && _arenaHalfWidth < 5.78f) _arenaHalfWidth = 5.78f;
                }

                int minCol = (_arenaHalfWidth > 6.5f) ? 0 : ((_arenaHalfWidth > 5.2f) ? 1 : 2);
                int maxCol = 10 - minCol;

                // 4. Свободное координатное прицеливание по яме (строго выше героя) с расчётом рикошетов
                float minAllowedAimY = Mathf.Clamp(py + 0.5f, -8.8f, 9.2f);
                float bestTargetX = px;
                float bestTargetY = Mathf.Clamp(py + 6.0f, minAllowedAimY, 9.2f);
                float bestAimScore = -9999f;
                const float minShootDirY = 0.20f; // Минимальный синус угла (~11.5° вверх от горизонтали)

                if (_enemyPositions.Count > 0)
                {
                    float wallLeft = -_arenaHalfWidth;
                    float wallRight = _arenaHalfWidth;
                    float wallTop = 10.2f;
                    float wallBottom = -9.6f;

                    Vector2 targetEnemy = new Vector2(lowestEnemyX, lowestEnemyY);
                    bool hasEnemyBehind = false;
                    float worstBehindY = 99f;

                    foreach (var ep in _enemyPositions)
                    {
                        if (ep.y < py - 0.1f && ep.y < worstBehindY)
                        {
                            worstBehindY = ep.y;
                            targetEnemy = ep;
                            hasEnemyBehind = true;
                        }
                    }

                    if (!hasEnemyBehind && _enemyPositions.Count > 0)
                    {
                        Vector2 closest = _enemyPositions[0];
                        float distClosestSq = (closest.x - px) * (closest.x - px) + (closest.y - py) * (closest.y - py);
                        if (distClosestSq < 6.25f)
                        {
                            targetEnemy = closest;
                        }
                    }

                    for (int i = 0; i <= 157; i++)
                    {
                        Vector2 origDir;
                        bool isDirectShot = false;
                        if (i == 157)
                        {
                            Vector2 toTarget = new Vector2(targetEnemy.x - px, targetEnemy.y - py);
                            if (toTarget.sqrMagnitude < 0.001f) continue;
                            origDir = toTarget.normalized;
                            if (origDir.y < minShootDirY) continue;
                            isDirectShot = true;
                        }
                        else
                        {
                            float deg = 12f + i;
                            float rad = deg * Mathf.Deg2Rad;
                            origDir = new Vector2(Mathf.Cos(rad), Mathf.Sin(rad));
                        }

                        Vector2 dir = origDir;
                        Vector2 curPos = new Vector2(px, py);
                        Vector2 aimPointInPit = curPos + origDir * 5.0f;
                        bool foundFirstAnchor = false;

                        if (isDirectShot && targetEnemy.y >= minAllowedAimY)
                        {
                            aimPointInPit = targetEnemy;
                            foundFirstAnchor = true;
                        }

                        bool hitPriority = false;
                        float minDistToPrioritySq = 9999f;
                        float crowdScore = 0f;
                        int bounces = 0;
                        float stepDist = 0.50f;

                        for (int step = 1; step <= 60; step++)
                        {
                            curPos += dir * stepDist;

                            bool bouncedThisStep = false;
                            if (curPos.x <= wallLeft)
                            {
                                curPos.x = wallLeft + (wallLeft - curPos.x);
                                dir.x = -dir.x;
                                bounces++;
                                bouncedThisStep = true;
                            }
                            else if (curPos.x >= wallRight)
                            {
                                curPos.x = wallRight - (curPos.x - wallRight);
                                dir.x = -dir.x;
                                bounces++;
                                bouncedThisStep = true;
                            }

                            if (curPos.y >= wallTop)
                            {
                                curPos.y = wallTop - (curPos.y - wallTop);
                                dir.y = -dir.y;
                                bounces++;
                                bouncedThisStep = true;
                            }
                            else if (curPos.y <= wallBottom)
                            {
                                curPos.y = wallBottom + (wallBottom - curPos.y);
                                dir.y = -dir.y;
                                bounces++;
                                bouncedThisStep = true;
                            }

                            // Ставим прицел только в точку выше героя (либо первый контакт со стеной/врагом выше py)
                            if (!foundFirstAnchor && bouncedThisStep && curPos.y >= minAllowedAimY)
                            {
                                aimPointInPit = new Vector2(
                                    Mathf.Clamp(curPos.x, -_arenaHalfWidth, _arenaHalfWidth),
                                    Mathf.Clamp(curPos.y, minAllowedAimY, 9.2f)
                                );
                                foundFirstAnchor = true;
                            }

                            if (bounces > 6) break;

                            float dPrioSq = (curPos.x - targetEnemy.x) * (curPos.x - targetEnemy.x) +
                                            (curPos.y - targetEnemy.y) * (curPos.y - targetEnemy.y);
                            if (dPrioSq < minDistToPrioritySq)
                                minDistToPrioritySq = dPrioSq;

                            if (dPrioSq < 1.35f)
                            {
                                hitPriority = true;
                                if (!foundFirstAnchor && curPos.y >= minAllowedAimY)
                                {
                                    aimPointInPit = curPos;
                                    foundFirstAnchor = true;
                                }
                            }

                            foreach (var ep in _enemyPositions)
                            {
                                float dSq = (curPos.x - ep.x) * (curPos.x - ep.x) + (curPos.y - ep.y) * (curPos.y - ep.y);
                                if (dSq < 1.2f)
                                {
                                    crowdScore += 1.0f + (bounces * 0.65f);
                                    if (!foundFirstAnchor && ep.y >= minAllowedAimY)
                                    {
                                        aimPointInPit = ep;
                                        foundFirstAnchor = true;
                                    }
                                }
                            }
                        }

                        float totalScore = hitPriority
                            ? (1000f + crowdScore)
                            : (-minDistToPrioritySq + crowdScore * 0.12f);

                        if (totalScore > bestAimScore)
                        {
                            bestAimScore = totalScore;
                            bestTargetX = Mathf.Clamp(aimPointInPit.x, -_arenaHalfWidth, _arenaHalfWidth);
                            bestTargetY = Mathf.Clamp(aimPointInPit.y, minAllowedAimY, 9.2f);
                        }
                    }
                }

                // Бинарная запись 30 float напрямую в Shared Memory (0..119 байт)
                _stateOut[0] = stateCode;
                _stateOut[1] = hp;
                _stateOut[2] = _justRevived ? -maxHp : maxHp;
                _stateOut[3] = xp;
                _stateOut[4] = tgtXp;
                _stateOut[5] = px;
                _stateOut[6] = py;
                _stateOut[7] = hasGem;
                _stateOut[8] = gemDx;
                _stateOut[9] = gemDy;
                _stateOut[10] = e1x;
                _stateOut[11] = e1y;
                _stateOut[12] = e2x;
                _stateOut[13] = e2y;
                _stateOut[14] = e3x;
                int encodedEnemyCount = _cachedHasBallHit ? (enemyCount + 1000) : enemyCount;
                _stateOut[15] = e3y;
                _stateOut[16] = encodedEnemyCount;
                _stateOut[17] = lowestEnemyX;
                _stateOut[18] = lowestEnemyY;
                _stateOut[19] = IsHeroTactician() ? -(pickupCount + 1) : pickupCount;
                _stateOut[20] = p1x;
                _stateOut[21] = p1y;
                _stateOut[22] = p2x;
                _stateOut[23] = p2y;
                _stateOut[24] = p3x;
                _stateOut[25] = p3y;
                _stateOut[26] = p4x;
                _stateOut[27] = p4y;
                _stateOut[28] = bestTargetX;
                _stateOut[29] = bestTargetY;

                Marshal.Copy(_stateOut, 0, _pBuf, 30);

                if (stateCode == 0 && _justRevived)
                {
                    _justRevived = false;
                }

                var visibleOptions = new List<string>();
                string menuFlags = "";
                if (LevelUpUI.I != null && LevelUpUI.I.gameObject.activeInHierarchy)
                {
                    var rerollBtn = FindCoolButton("RowBtns", "BtnReroll", 0);
                    var banishBtn = FindCoolButton("RowBtns", "BtnBanish", 0);
                    if (rerollBtn != null && rerollBtn.IsInteractable()) menuFlags += "[reroll]";
                    if (banishBtn != null && banishBtn.IsInteractable()) menuFlags += "[banish]";
                    if (_banishModeActive) menuFlags += "[banish_active]";
                    if (!string.IsNullOrEmpty(_lastManualMenuAction))
                    {
                        menuFlags += $"[manual:{_lastManualMenuAction}]";
                        _lastManualMenuAction = ""; // Отправляем один раз
                    }
                    var coolBtns = UnityEngine.Object.FindObjectsOfType<CoolButton>();
                    var cardBtns = new List<CoolButton>();
                    foreach (var b in coolBtns)
                    {
                        if (b == null || !b.gameObject.activeInHierarchy || !b.IsInteractable()) continue;
                        string bName = b.gameObject.name;
                        if (bName.StartsWith("LevelUpBtn") || bName.StartsWith("EvoSelectBtn") || bName.StartsWith("ComboSelectBtn"))
                        {
                            cardBtns.Add(b);
                        }
                    }
                    cardBtns.Sort((a, b) => a.transform.position.x.CompareTo(b.transform.position.x));
                    for (int i = 0; i < Mathf.Min(cardBtns.Count, 5); i++)
                    {
                        string bName = cardBtns[i].gameObject.name;
                        string prefix = bName.StartsWith("EvoSelectBtn") ? "evo:" : (bName.StartsWith("ComboSelectBtn") ? "combo:" : "");
                        string selTag = "";
                        if (bName.StartsWith("ComboSelectBtn"))
                        {
                            var cItem = cardBtns[i].GetComponent<ComboSelectItem>();
                            if (cItem != null && cItem.IsSelected) selTag = "[sel]";
                        }
                        visibleOptions.Add(prefix + selTag + GetCleanItemId(cardBtns[i].gameObject));
                    }
                }
                else
                {
                    _banishModeActive = false;
                }

                string payload = $"picked:{_lastPickedItemName}|flags:{menuFlags}|" + string.Join("|", visibleOptions);
                Array.Clear(_cardsByteBuf, 0, _cardsByteBuf.Length);
                byte[] utf8 = System.Text.Encoding.UTF8.GetBytes(payload);
                int copyLen = Mathf.Min(utf8.Length, _cardsByteBuf.Length - 2);
                BitConverter.GetBytes((ushort)copyLen).CopyTo(_cardsByteBuf, 0);
                Array.Copy(utf8, 0, _cardsByteBuf, 2, copyLen);
                Marshal.Copy(_cardsByteBuf, 0, IntPtr.Add(_pBuf, 128), _cardsByteBuf.Length);
            }
            catch { }
        }
		
        private void DetectManualMenuClicks()
        {
            if (_botActive) return; // Отслеживаем только в ручном режиме (human_mode)
            try
            {
                if (LevelUpUI.I != null && LevelUpUI.I.gameObject.activeInHierarchy && Input.GetMouseButtonDown(0))
                {
                    var ev = EventSystem.current;
                    if (ev != null && ev.currentSelectedGameObject != null)
                    {
                        string selName = ev.currentSelectedGameObject.name;
                        if (selName == "BtnReroll")
                        {
                            _banishModeActive = false;
                            _lastManualMenuAction = "reroll";
                        }
                        else if (selName == "BtnBanish")
                        {
                            _banishModeActive = !_banishModeActive;
                            if (_banishModeActive) _lastManualMenuAction = "banish";
                        }
                        else if (selName.StartsWith("LevelUpBtn"))
                        {
                            _banishModeActive = false;
                        }
                    }
                }
            }
            catch { }
        }
		
        private int _lastLobbyCmdId = 0;

        private string GetTmpTextByParentAndName(string parentName, string objName)
        {
            var tmpObjs = UnityEngine.Object.FindObjectsOfType(Il2CppInterop.Runtime.Il2CppType.Of<TMPro.TextMeshProUGUI>());
            foreach (var obj in tmpObjs)
            {
                var t = obj.TryCast<TMPro.TextMeshProUGUI>();
                if (t == null || !t.gameObject.activeInHierarchy) continue;
                if (t.gameObject.name == objName && t.transform.parent != null && t.transform.parent.name == parentName)
                {
                    return (t.text ?? "").Replace("\n", " ").Trim();
                }
            }
            return "";
        }

        private CoolButton FindCoolButton(string parentName, string objName, int index = 0)
        {
            var allBtns = UnityEngine.Object.FindObjectsOfType<CoolButton>();
            var list = new List<CoolButton>();
            foreach (var b in allBtns)
            {
                if (b == null || !b.gameObject.activeInHierarchy) continue;
                if (b.gameObject.name == objName && b.transform.parent != null && b.transform.parent.name == parentName)
                {
                    list.Add(b);
                }
            }
            if (index >= 0 && index < list.Count)
                return list[index];
            return null;
        }

        private bool IsButtonVisiblyActive(CoolButton btn)
        {
            if (btn == null || !btn.gameObject.activeInHierarchy || !btn.IsInteractable())
                return false;
            var cg = btn.GetComponentInParent<CanvasGroup>();
            if (cg != null && cg.alpha < 0.5f)
                return false;
            var img = btn.GetComponent<UnityEngine.UI.Image>();
            if (img != null && img.color.a < 0.5f)
                return false;
            return true;
        }

        private void ProcessLobbyBridge()
        {
            if (_pBuf == IntPtr.Zero) return;

            try
            {
                // Читаем команду от auto_lobby.py со смещения 600 байт: [cmdId, cmdType, arg1]
                int cmdId = Marshal.ReadInt32(_pBuf, 600);
                int cmdType = Marshal.ReadInt32(_pBuf, 604);
                int arg1 = Marshal.ReadInt32(_pBuf, 608);

                if (cmdId != 0 && cmdId != _lastLobbyCmdId)
                {
                    _lastLobbyCmdId = cmdId;
                    if (cmdType == 1) // Клик по SelectCharItem(Clone) по индексу arg1
                    {
                        var chars = new List<CoolButton>();
                        foreach (var b in UnityEngine.Object.FindObjectsOfType<CoolButton>())
                        {
                            if (b != null && b.gameObject.activeInHierarchy && b.IsInteractable() &&
                                b.gameObject.name.StartsWith("SelectCharItem") &&
                                b.transform.parent != null && b.transform.parent.name == "Content")
                            {
                                chars.Add(b);
                            }
                        }
						chars.Sort((a, b) =>
						{
							float dy = b.transform.position.y - a.transform.position.y;
							if (Mathf.Abs(dy) > 0.15f) return dy > 0 ? 1 : -1;
							return a.transform.position.x.CompareTo(b.transform.position.x);
						});
                        if (arg1 >= 0 && arg1 < chars.Count)
                        {
                            SimulatePointerClick(chars[arg1].gameObject);
                            chars[arg1].OnClicked?.Invoke();
                        }
                    }
                    else if (cmdType == 2) // Нажать "Выбрать" в CHAR_SELECT (WrapperUnlocked/WrapperBtns -> BtnPlay)
                    {
                        var btn = FindCoolButton("WrapperBtns", "BtnPlay", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }
                    else if (cmdType == 3) // Нажать слот второго героя в LOADOUT (WrapperFusion -> WrapperChar2)
                    {
                        var btn = FindCoolButton("WrapperFusion", "WrapperChar2", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }
                    else if (cmdType == 4) // Нажать "Продолжить" в LOADOUT (WrapperHome -> BtnPlay)
                    {
                        var btn = FindCoolButton("WrapperHome", "BtnPlay", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }
                    else if (cmdType == 5) // Клик по уровню SelectLevelItem по индексу arg1 (0..7)
                    {
                        _isVastVoidLevel = (arg1 == 7);
                        string targetName = (arg1 == 0) ? "SelectLevelItem" : $"SelectLevelItem ({arg1})";
                        var btn = FindCoolButton("Content", targetName, 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }
                    else if (cmdType == 6) // Переключить сложность вправо (WrapperMode -> BtnRight)
                    {
                        var btn = FindCoolButton("WrapperMode", "BtnRight", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                        }
                    }
                    else if (cmdType == 7) // Нажать "Играть" в LEVEL_SELECT (WrapperInfo/WrapperBtns -> BtnPlay)
                    {
                        var btn = FindCoolButton("WrapperBtns", "BtnPlay", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }
                    else if (cmdType == 8) // Сбросить сложность влево (WrapperMode -> BtnLeft)
                    {
                        var btn = FindCoolButton("WrapperMode", "BtnLeft", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                        }
                    }
                    else if (cmdType == 9) // Переключить на "Новая игра+" (HeaderNGPlus -> BtnRight)
                    {
                        var btn = FindCoolButton("HeaderNGPlus", "BtnRight", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                        }
                    }
                    else if (cmdType == 10) // Нажать "Хорошо" в диалоге несовместимости героев (Backing/RowBtns -> BtnOk)
                    {
                        var btn = FindCoolButton("RowBtns", "BtnOk", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }
					else if (cmdType == 11) // Нажать нижнюю кнопку "Нет"
					{
						var noBtns = new List<CoolButton>();
						foreach (var b in UnityEngine.Object.FindObjectsOfType<CoolButton>())
						{
							if (b != null && b.gameObject.activeInHierarchy && b.IsInteractable() &&
								b.transform.parent != null && b.transform.parent.name == "RowBtns")
								noBtns.Add(b);
						}
						if (noBtns.Count >= 2)
						{
							noBtns.Sort((a, b) => a.transform.position.y.CompareTo(b.transform.position.y));
							SimulatePointerClick(noBtns[0].gameObject);
							noBtns[0].OnClicked?.Invoke();
						}
					}
                    else if (cmdType == 12) // Нажать "Хорошо" в окне ресурсов базы (Backing/RowBtn -> BtnContinue)
                    {
                        var btn = FindCoolButton("RowBtn", "BtnContinue", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }
                    else if (cmdType == 13) // Нажать "Играть" на базе (SidebarRowPlay -> BtnPlay)
                    {
                        var btn = FindCoolButton("SidebarRowPlay", "BtnPlay", 0);
                        if (btn != null && btn.IsInteractable())
                        {
                            SimulatePointerClick(btn.gameObject);
                            btn.OnClicked?.Invoke();
                        }
                    }					
                }

                // Формируем состояние лобби и записываем со смещения 640 байт
                string screen = "NONE";
                var allBtnsNow = UnityEngine.Object.FindObjectsOfType<CoolButton>();
                int charItemsCount = 0;
                int levelItemsCount = 0;
                bool hasLoadout = false;
                var checkStates = new List<string>();
                foreach (var b in allBtnsNow)
                {
                    if (b == null || !b.gameObject.activeInHierarchy) continue;
                    string bName = b.gameObject.name;
                    string pName = (b.transform.parent != null) ? b.transform.parent.name : "";

                    if (pName == "Content" && bName.StartsWith("SelectCharItem") && b.IsInteractable())
                        charItemsCount++;
                    else if (pName == "WrapperFusion" && bName == "WrapperChar2")
                        hasLoadout = true;
                    else if (pName == "Content" && bName.StartsWith("SelectLevelItem"))
                        levelItemsCount++;
                    else if (pName == "WrapperChars" && bName.StartsWith("LevelCharItem"))
                    {
                        string smallIcon = "";
                        bool hasCheck = false;
                        foreach (var img in b.GetComponentsInChildren<UnityEngine.UI.Image>(true))
                        {
                            if (img == null || !img.gameObject.activeInHierarchy || img.sprite == null) continue;
                            string sName = img.sprite.name;
                            if (sName.StartsWith("char_icons_small_"))
                                smallIcon = sName;
                            else if (sName == "icon_check")
                                hasCheck = true;
                        }
                        if (!string.IsNullOrEmpty(smallIcon))
                            checkStates.Add($"{smallIcon}:{(hasCheck ? 1 : 0)}");
                    }
                }

                if (charItemsCount > 0) screen = "CHAR_SELECT";
                else if (hasLoadout) screen = "LOADOUT";
                else if (levelItemsCount > 0) screen = "LEVEL_SELECT";
				
                var basePlayBtn = FindCoolButton("SidebarRowPlay", "BtnPlay", 0);
                var offlineOkBtn = FindCoolButton("RowBtn", "BtnContinue", 0);
                if (screen == "NONE" && GameMgr.I == null && (basePlayBtn != null || offlineOkBtn != null))
                {
                    screen = "BASE";
                }

                var dialogOkBtn = FindCoolButton("RowBtns", "BtnOk", 0);
                int rowBtnsCount = 0;
                foreach (var b in allBtnsNow)
                {
                    if (b != null && b.gameObject.activeInHierarchy && b.transform.parent != null && b.transform.parent.name == "RowBtns")
                        rowBtnsCount++;
                }
                string sb = $"SCREEN={screen}\n";
                sb += $"ACK_CMD={cmdId}\n";
                sb += $"HAS_DIALOG_OK={(dialogOkBtn != null && dialogOkBtn.gameObject.activeInHierarchy ? 1 : 0)}\n";
                sb += $"HAS_CONFIRM_DIALOG={(rowBtnsCount >= 2 ? 1 : 0)}\n";
                sb += $"HAS_OFFLINE_OK={(offlineOkBtn != null && offlineOkBtn.gameObject.activeInHierarchy ? 1 : 0)}\n";

                if (screen == "CHAR_SELECT")
                {
                    // Собираем имена всех активных спрайтов внутри WrapperDetails и выбранного SelectCharItem
                    var foundSprites = new List<string>();
                    foreach (var img in UnityEngine.Object.FindObjectsOfType<UnityEngine.UI.Image>())
                    {
                        if (img == null || !img.gameObject.activeInHierarchy || img.sprite == null) continue;
                        string sName = img.sprite.name;
                        if (sName.StartsWith("char_") || sName.StartsWith("icon_char") || sName.Contains("portrait"))
                        {
                            Transform p = img.transform.parent;
                            while (p != null)
                            {
                                if (p.name == "WrapperDetails" || p.name == "WrapperCharInfo")
                                {
                                    if (!foundSprites.Contains(sName)) foundSprites.Add(sName);
                                    break;
                                }
                                p = p.parent;
                            }
                        }
                    }

                    sb += $"CHAR_COUNT={charItemsCount}\n";
                    sb += $"SEL_NAME={GetTmpTextByParentAndName("WrapperDetails", "TxtName")}\n";
                    sb += $"SEL_SPRITE={string.Join(",", foundSprites)}\n";
                    sb += $"SEL_LVL={GetTmpTextByParentAndName("WrapperLvl", "TxtLvl")}\n";
                    sb += $"SEL_XP={GetTmpTextByParentAndName("WrapperLvl", "TxtXP")}\n";
                    sb += $"CAN_SELECT={(FindCoolButton("WrapperBtns", "BtnPlay", 0) != null ? 1 : 0)}\n";
                }
                else if (screen == "LOADOUT")
                {
                    bool hasPartner = false;
                    var char2Btn = FindCoolButton("WrapperFusion", "WrapperChar2", 0);
                    if (char2Btn != null)
                    {
                        foreach (var img in char2Btn.GetComponentsInChildren<UnityEngine.UI.Image>(true))
                        {
                            if (img != null && img.gameObject.activeInHierarchy && img.sprite != null &&
                                (img.sprite.name.StartsWith("char_icons_") || img.sprite.name.StartsWith("char_portrait_")))
                            {
                                hasPartner = true;
                                break;
                            }
                        }
                    }
                    sb += $"CHAR1={GetTmpTextByParentAndName("WrapperCharInfo", "TxtName")}\n";
                    sb += $"CHAR2={GetTmpTextByParentAndName("WrapperFusion", "TxtName (1)")}\n";
                    sb += $"HAS_PARTNER={(hasPartner ? 1 : 0)}\n";
                }
                else if (screen == "LEVEL_SELECT")
                {
                    var playBtn = FindCoolButton("WrapperBtns", "BtnPlay", 0);
                    var nextModeBtn = FindCoolButton("WrapperMode", "BtnRight", 0);
                    var prevModeBtn = FindCoolButton("WrapperMode", "BtnLeft", 0);
                    var ngRightBtn = FindCoolButton("HeaderNGPlus", "BtnRight", 0);

                    sb += $"LEVEL_COUNT={levelItemsCount}\n";
                    sb += $"CUR_GROUP={GetTmpTextByParentAndName("HeaderNGPlus", "TxtTitle")}\n";
                    sb += $"CUR_LEVEL={GetTmpTextByParentAndName("WrapperInfo", "TxtName")}\n";
                    sb += $"CUR_MODE={GetTmpTextByParentAndName("WrapperMode", "TxtModeName")}\n";
                    sb += $"CAN_PLAY_LVL={(IsButtonVisiblyActive(playBtn) ? 1 : 0)}\n";
                    sb += $"CAN_NEXT_MODE={(IsButtonVisiblyActive(nextModeBtn) ? 1 : 0)}\n";
                    sb += $"CAN_PREV_MODE={(IsButtonVisiblyActive(prevModeBtn) ? 1 : 0)}\n";
                    sb += $"HAS_NG_PLUS={(IsButtonVisiblyActive(ngRightBtn) ? 1 : 0)}\n";
                    sb += $"CHECKS={string.Join(",", checkStates)}\n";
                }

                byte[] bytes = System.Text.Encoding.UTF8.GetBytes(sb);
                int maxLen = Math.Min(bytes.Length, 1380);
                Marshal.WriteInt32(_pBuf, 640, maxLen);
                Marshal.Copy(bytes, 0, IntPtr.Add(_pBuf, 644), maxLen);
            }
            catch { }
        }

        public void OnDestroy()
        {
            if (Player.I != null) Player.I.IsOverridingInput = false;
            if (_pBuf != IntPtr.Zero) UnmapViewOfFile(_pBuf);
            if (_hMapFile != IntPtr.Zero) CloseHandle(_hMapFile);
        }
    }
}
