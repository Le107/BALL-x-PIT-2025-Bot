using System;
using System.Collections.Generic;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;
using BepInEx;
using BepInEx.Unity.IL2CPP;
using Il2CppInterop.Runtime.Injection;
using UnityEngine;

namespace BallXPitBotPlugin
{
    [BepInPlugin("com.user.ballxpit.bot", "BallXPit RL Bot Bridge", "1.0.0")]
    public class Plugin : BasePlugin
    {
        public override void Load()
        {
            Log.LogInfo("Загрузка плагина BallXPit RL Bot Bridge (Enemies + Safe Gems)...");
            ClassInjector.RegisterTypeInIl2Cpp<BotBridgeBehaviour>();
            
            var go = new GameObject("BallXPitBotBridge");
            GameObject.DontDestroyOnLoad(go);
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
        private float _cmdMoveX = 0f;
        private float _cmdMoveY = 0f;
        private float _targetTimeScale = 1.0f;
        private int _uiBtnIndex = -1;
        private int _ballPickCursor = 0;
		private float _arenaHalfWidth = 4.50f;
        private string _lastCmdTimestamp = "";
        private float _lastCmdTime = 0f;

        public void Start()
        {
            _hMapFile = CreateFileMapping(new IntPtr(-1), IntPtr.Zero, 0x04, 0, 1024, "BallXPitBotMem");
            if (_hMapFile != IntPtr.Zero)
            {
                _pBuf = MapViewOfFile(_hMapFile, 0xF001F, 0, 0, new UIntPtr(1024));
            }
        }

        public void Update()
        {
            if (_pBuf == IntPtr.Zero) return;
            ReadCommandFromMemory();
            ApplyControl();
            WriteStateToMemory();
        }

        private void ReadCommandFromMemory()
        {
            try
            {
                byte[] buf = (byte[])Array.CreateInstance(typeof(byte), 512);
                Marshal.Copy(IntPtr.Add(_pBuf, 512), buf, 0, 512);
                string msg = Encoding.UTF8.GetString(buf).TrimEnd('\0');
                
                if (!string.IsNullOrEmpty(msg))
                {
                    string[] parts = msg.Split('|');
                    if (parts.Length >= 6)
                    {
                        string ts = parts.GetValue(0)?.ToString() ?? "";
                        _botActive = parts.GetValue(1)?.ToString() == "1";
                        _cmdMoveX = float.Parse(parts.GetValue(2)!.ToString()!, CultureInfo.InvariantCulture);
                        _cmdMoveY = float.Parse(parts.GetValue(3)!.ToString()!, CultureInfo.InvariantCulture);
                        _targetTimeScale = float.Parse(parts.GetValue(4)!.ToString()!, CultureInfo.InvariantCulture);
                        int requestedBtn = int.Parse(parts.GetValue(5)!.ToString()!, CultureInfo.InvariantCulture);

                        if (ts != _lastCmdTimestamp && requestedBtn >= 0)
                        {
                            _uiBtnIndex = requestedBtn;
                        }
                        _lastCmdTimestamp = ts;
                        _lastCmdTime = Time.unscaledTime;
                    }
                }
            }
            catch { }

            if (Time.unscaledTime - _lastCmdTime > 1.0f)
            {
                _botActive = false;
                _targetTimeScale = 1.0f;
                _uiBtnIndex = -1;
            }
        }

        private void ApplyControl()
        {
            if (Player.I != null)
            {
                if (_botActive)
                {
                    Player.I.IsOverridingInput = true;
                    Player.I.InputXOverride = _cmdMoveX;
                    Player.I.InputYOverride = _cmdMoveY;
                }
                else
                {
                    Player.I.IsOverridingInput = false;
                }
            }

            if (_botActive && _uiBtnIndex >= 0)
            {
                int idxToClick = _uiBtnIndex;
                _uiBtnIndex = -1;
                ClickCoolButtonInMemory(idxToClick);
            }
        }

        private void ClickCoolButtonInMemory(int index)
        {
            try
            {
                var allButtons = UnityEngine.Object.FindObjectsOfType<CoolButton>();
                var activeButtons = new List<CoolButton>();

                foreach (var btn in allButtons)
                {
                    if (btn == null || !btn.gameObject.activeInHierarchy || !btn.IsInteractable())
                        continue;

                    // Запрещаем нажимать любые кнопки в правом верхнем углу экрана (кнопки скорости)
                    Vector3 screenPos = btn.transform.position;
                    if (screenPos.x > Screen.width * 0.72f && screenPos.y > Screen.height * 0.85f)
                        continue;

                    string nameLower = btn.gameObject.name.ToLower();
                    if (nameLower.Contains("pause") || nameLower.Contains("settings") || 
                        nameLower.Contains("options") || nameLower.Contains("autofire") ||
                        nameLower.Contains("cheats") || nameLower.Contains("shoot") ||
                        nameLower.Contains("detail") || nameLower.Contains("info") || 
                        nameLower.Contains("more") || nameLower.Contains("quit") || 
                        nameLower.Contains("base") || nameLower.Contains("menu") ||
                        nameLower.Contains("encyclopedia") || nameLower.Contains("speed") ||
                        nameLower.Contains("fast") || nameLower.Contains("time"))
                        continue;

                    activeButtons.Add(btn);
                }

                if (activeButtons.Count > 0)
                {
                    CoolButton targetBtn = null;

                    // Приоритет 1: Развитие
                    foreach (var btn in activeButtons)
                    {
                        string n = btn.gameObject.name.ToLower();
                        if (n.Contains("evolv") || n.Contains("evolut")) { targetBtn = btn; break; }
                    }

                    // Приоритет 2: Слияние
                    if (targetBtn == null)
                    {
                        foreach (var btn in activeButtons)
                        {
                            string n = btn.gameObject.name.ToLower();
                            if (n.Contains("fuse") || n.Contains("fusion") || n.Contains("combin") || n.Contains("merge")) { targetBtn = btn; break; }
                        }
                    }

                    // Приоритет 3: Расщепление
                    if (targetBtn == null)
                    {
                        foreach (var btn in activeButtons)
                        {
                            string n = btn.gameObject.name.ToLower();
                            if (n.Contains("split") || n.Contains("fission") || n.Contains("divid")) { targetBtn = btn; break; }
                        }
                    }

                    // Приоритет 4: Подтверждение / Продолжить / Повторить
                    if (targetBtn == null)
                    {
                        foreach (var btn in activeButtons)
                        {
                            string n = btn.gameObject.name.ToLower();
                            if (n.Contains("retry") || n.Contains("restart") || n.Contains("again") || n.Contains("repeat") ||
                                n.Contains("continue") || n.Contains("proceed") || n.Contains("confirm") || n.Contains("ok"))
                            {
                                targetBtn = btn;
                                break;
                            }
                        }
                    }

                    // Приоритет 5: Перебор шаров или карточек улучшений
                    if (targetBtn == null)
                    {
                        int safeIdx = (_ballPickCursor + index) % activeButtons.Count;
                        _ballPickCursor++;
                        targetBtn = (CoolButton)activeButtons.ToArray().GetValue(safeIdx)!;
                    }

                    if (targetBtn != null)
                    {
                        targetBtn.OnClicked?.Invoke();
                        var evSystem = UnityEngine.EventSystems.EventSystem.current;
                        if (evSystem != null)
                        {
                            targetBtn.OnSubmit(new UnityEngine.EventSystems.BaseEventData(evSystem));
                        }
                    }
                }
            }
            catch { }
        }

        private void WriteStateToMemory()
        {
            try
            {
                int stateCode = 3; // По умолчанию 3 (База / Вне боя — полная пауза бота)
                if (GameMgr.I != null)
                {
                    var st = GameMgr.I.CurState;
                    if (st == GameState.kPlaying) stateCode = 0;
                    else if (st == GameState.kGameOver) stateCode = 2;
                    else stateCode = 1;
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
                var enemyPositions = new List<Vector2>();
                float lowestEnemyX = 0f;
                float lowestEnemyY = 99f;

                var enemies = UnityEngine.Object.FindObjectsOfType<EnemyMeshController>();
                foreach (var en in enemies)
                {
                    if (en != null && en.gameObject.activeInHierarchy)
                    {
                        Vector3 ep = en.transform.position;
                        enemyPositions.Add(new Vector2(ep.x, ep.y));
                        if (ep.y < lowestEnemyY)
                        {
                            lowestEnemyY = ep.y;
                            lowestEnemyX = ep.x;
                        }
                    }
                }

                int enemyCount = enemyPositions.Count;
                enemyPositions.Sort((a, b) =>
                {
                    float da = (a.x - px) * (a.x - px) + (a.y - py) * (a.y - py);
                    float db = (b.x - px) * (b.x - px) + (b.y - py) * (b.y - py);
                    return da.CompareTo(db);
                });

                float e1x = 99f, e1y = 99f, e2x = 99f, e2y = 99f, e3x = 99f, e3y = 99f;
                if (enemyPositions.Count > 0) { var e = (Vector2)enemyPositions.ToArray().GetValue(0)!; e1x = e.x - px; e1y = e.y - py; }
                if (enemyPositions.Count > 1) { var e = (Vector2)enemyPositions.ToArray().GetValue(1)!; e2x = e.x - px; e2y = e.y - py; }
                if (enemyPositions.Count > 2) { var e = (Vector2)enemyPositions.ToArray().GetValue(2)!; e3x = e.x - px; e3y = e.y - py; }

                // 2. Собираем угрозы от стрел, лучей лазеров, ледяных щитов, руки скелета и красных зон артиллерии!
                var projectileThreats = new List<Vector2>();

                var arrows = UnityEngine.Object.FindObjectsOfType<ArrowObj>();
                foreach (var arr in arrows)
                {
                    if (arr != null && arr.gameObject.activeInHierarchy)
                    {
                        Vector3 ap = arr.transform.position;
                        projectileThreats.Add(new Vector2(ap.x, ap.y));
                    }
                }

                // Ледяные щиты Королевы Йети (босс 2 уровня)
                var iceShields = UnityEngine.Object.FindObjectsOfType<GridPieceObjYetiQueenShield>();
                foreach (var sh in iceShields)
                {
                    if (sh != null && sh.gameObject.activeInHierarchy)
                    {
                        Vector3 sp = sh.transform.position;
                        projectileThreats.Add(new Vector2(sp.x, sp.y));
                    }
                }

                // Все активные кусочки сетки (GridPieceObj), среди которых рука скелета (Punch/Hand) и снаряды/зоны грибной пушки (ShroomCannon)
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
                        projectileThreats.Add(new Vector2(gpPos.x, gpPos.y));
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
                            float len = (lz.Length > 1f) ? lz.Length : 18f;
                            Vector2 toPlayer = new Vector2(px - start.x, py - start.y);
                            float proj = Mathf.Clamp(Vector2.Dot(toPlayer, dir2D), 0f, len);
                            Vector2 closestPointOnBeam = new Vector2(start.x, start.y) + dir2D * proj;
                            projectileThreats.Add(closestPointOnBeam);
                        }
                    }
                }

                projectileThreats.Sort((a, b) =>
                {
                    float da = (a.x - px) * (a.x - px) + (a.y - py) * (a.y - py);
                    float db = (b.x - px) * (b.x - px) + (b.y - py) * (b.y - py);
                    return da.CompareTo(db);
                });

                float p1x = 99f, p1y = 99f, p2x = 99f, p2y = 99f;
                if (projectileThreats.Count > 0) { var p = (Vector2)projectileThreats.ToArray().GetValue(0)!; p1x = p.x - px; p1y = p.y - py; }
                if (projectileThreats.Count > 1) { var p = (Vector2)projectileThreats.ToArray().GetValue(1)!; p2x = p.x - px; p2y = p.y - py; }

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
                    foreach (var ep in enemyPositions)
                    {
                        float dSq = (gp.x - ep.x) * (gp.x - ep.x) + (gp.y - ep.y) * (gp.y - ep.y);
                        if (dSq < minEnemyDistSq) minEnemyDistSq = dSq;
                    }
                    // Учитываем также летящие рядом стрелы/лазеры, чтобы не бежать за кристаллом прямо под луч!
                    foreach (var pr in projectileThreats)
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

                // Автоматически определяем текущую ширину арены (7, 9 или 11 колонок)
                if (stateCode == 2 || stateCode == 3)
                {
                    _arenaHalfWidth = 4.50f; // Сброс на 7 колонок при поражении или выходе на базу
                }
                else if (stateCode == 0)
                {
                    float maxAbsX = Mathf.Abs(px);
                    foreach (var ep in enemyPositions)
                    {
                        if (Mathf.Abs(ep.x) > maxAbsX) maxAbsX = Mathf.Abs(ep.x);
                    }
                    if (hasGem > 0.5f && Mathf.Abs(bestGemPos.x) > maxAbsX)
                    {
                        maxAbsX = Mathf.Abs(bestGemPos.x);
                    }

                    if (maxAbsX > 5.85f) _arenaHalfWidth = 7.06f;      // 3-й этап (главный босс): 11 колонок
                    else if (maxAbsX > 4.55f && _arenaHalfWidth < 5.78f) _arenaHalfWidth = 5.78f; // 2-й этап: 9 колонок
                }

                // Определяем диапазон доступных колонок на текущей стадии (из 11 возможных 0..10):
                // 7 колонок -> col 2..8 | 9 колонок -> col 1..9 | 11 колонок -> col 0..10
                int minCol = (_arenaHalfWidth > 6.5f) ? 0 : ((_arenaHalfWidth > 5.2f) ? 1 : 2);
                int maxCol = 10 - minCol;

                // 4. Прицеливание по сетке 11x10 (110 квадратов, индекс 0..109):
                int bestAimCell = 60; // Центр сетки (ряд 5, колонка 5)
                float bestAimScore = -9999f;

                if (enemyPositions.Count > 0 && lowestEnemyY < 50f)
                {
                    float wallLeft = -_arenaHalfWidth;
                    float wallRight = _arenaHalfWidth;

                    for (int cell = 0; cell < 110; cell++)
                    {
                        int col = cell % 11; // 0..10 (5 = центр)
                        if (col < minCol || col > maxCol) continue;

                        int row = cell / 11; // 0..9 (сверху вниз)

                        // Шаг одной колонки в мировых координатах = 1.2833f
                        float cellWorldX = (col - 5) * 1.2833f;
                        float cellWorldY = 8.8f - row * (16.8f / 9f);

                        Vector2 toCell = new Vector2(cellWorldX - px, cellWorldY - py);
                        if (toCell.sqrMagnitude < 0.05f) continue;

                        Vector2 dir = toCell.normalized;
                        if (dir.y < -0.15f) continue;

                        Vector2 curPos = new Vector2(px, py);
                        bool hitLowestFirst = false;
                        float minDistToLowestSq = 9999f;
                        float crowdScoreAfterHit = 0f;
                        int bounces = 0;
                        float stepDist = 0.38f;

                        for (int step = 1; step <= 68; step++)
                        {
                            curPos += dir * stepDist;
                            if (curPos.x <= wallLeft)
                            {
                                curPos.x = wallLeft + (wallLeft - curPos.x);
                                dir.x = -dir.x;
                                bounces++;
                            }
                            else if (curPos.x >= wallRight)
                            {
                                curPos.x = wallRight - (curPos.x - wallRight);
                                dir.x = -dir.x;
                                bounces++;
                            }

                            if (curPos.y > 10.5f || curPos.y < -10.0f || bounces > 5) break;

                            float dLowSq = (curPos.x - lowestEnemyX) * (curPos.x - lowestEnemyX) +
                                           (curPos.y - lowestEnemyY) * (curPos.y - lowestEnemyY);
                            if (dLowSq < minDistToLowestSq)
                                minDistToLowestSq = dLowSq;

                            if (dLowSq < 1.25f)
                            {
                                hitLowestFirst = true;
                            }

                            foreach (var ep in enemyPositions)
                            {
                                float dSq = (curPos.x - ep.x) * (curPos.x - ep.x) + (curPos.y - ep.y) * (curPos.y - ep.y);
                                if (dSq < 1.1f)
                                {
                                    float bounceMult = 1.0f + (bounces * 0.65f);
                                    crowdScoreAfterHit += bounceMult;
                                }
                            }
                        }

                        float totalScore = hitLowestFirst
                            ? (1000f + crowdScoreAfterHit)
                            : (-minDistToLowestSq + crowdScoreAfterHit * 0.1f);

                        if (totalScore > bestAimScore)
                        {
                            bestAimScore = totalScore;
                            bestAimCell = cell;
                        }
                    }
                }

                // Пишем 25 чисел в память (25-е число — индекс лучшего сектора прицеливания 0..109)
                var sb = new StringBuilder();
                sb.Append(stateCode).Append(';')
                  .Append(hp.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(maxHp.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(xp.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(tgtXp.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(px.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(py.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(hasGem.ToString("F0", CultureInfo.InvariantCulture)).Append(';')
                  .Append(gemDx.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(gemDy.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(e1x.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(e1y.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(e2x.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(e2y.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(e3x.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(e3y.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(enemyCount).Append(';')
                  .Append(lowestEnemyX.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(lowestEnemyY.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(pickupCount).Append(';')
                  .Append(p1x.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(p1y.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(p2x.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(p2y.ToString("F2", CultureInfo.InvariantCulture)).Append(';')
                  .Append(bestAimCell);
                string payload = sb.ToString();

                byte[] bytes = Encoding.UTF8.GetBytes(payload);
                byte[] padded = (byte[])Array.CreateInstance(typeof(byte), 512);
                Array.Copy(bytes, padded, Math.Min(bytes.Length, 511));
                Marshal.Copy(padded, 0, _pBuf, 512);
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
