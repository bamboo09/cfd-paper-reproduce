# cfd-paper-reproduce

从流体力学论文、作者数据或已有算例出发，实际求解指定工况，在论文采样位置逐点比较结果，交付一份可以独立重跑的报告。安装后可对 Agent 说“复现这篇论文图 4 的速度剖面，并给我误差表和重跑命令”。

## 安装与试跑

将本仓库克隆到 Agent 的技能目录。例如 Codex 用户可运行以下命令。启动器使用 Python 3.9+ 标准库，随包方腔示例另需 NumPy。

```sh
git clone https://github.com/bamboo09/cfd-paper-reproduce.git "${CODEX_HOME:-$HOME/.codex}/skills/cfd-paper-reproduce"
```

在克隆的仓库里，用装有 NumPy 的 Python 运行下列命令。在一个新目录生成输入快照、场数据、逐点误差、主报告和可独立执行的启动器。

```sh
python3 scripts/reproduce.py --out example-run
cd example-run
python3 reproduce.py --verify-existing .
python3 reproduce.py --case inputs --out ../replayed
```

自备算例可放在空交付目录的 `inputs/` 下，使用 `--in-place <交付目录>` 就地运行。所有数值对照集中在 `report.md`，辅助统计表可通过 `case.json` 声明。使用外部求解器前先检查适配器的输入和依赖。[算例包约定](references/case-bundle.md) · [Skill 入口](SKILL.md)

已有交付只需运行一次核验即可查看参考点数、达标与超限项数及各超限项的误差。对于 v0.2.0 的交付，可从新版本仓库运行 `python3 scripts/reproduce.py --verify-existing "<旧交付目录>"`。完整报告和 CSV 保存在原位置。

## 来源与许可

本 Skill 的原创程序与说明按 MIT 许可证提供，允许使用、修改、再发布和商用，须保留许可声明。示例保留基准数值的出处；引用论文或第三方资料时应注明原作者。[MIT 许可证](LICENSE) · [Ghia 等人的论文](https://doi.org/10.1016/0021-9991(82)90058-4) · [多技能项目来源](https://github.com/bamboo09/cfd-research/tree/d3b3d51647a66e77e47b7450088a77d6f0f58b6d/skills/cfd-paper-reproduce)
