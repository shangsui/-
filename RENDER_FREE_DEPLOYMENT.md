# Render 免费部署步骤

## 1. 创建 GitHub 仓库

在 GitHub 新建一个仓库，例如：

```text
lingshan-ai-guide
```

建议先建私有仓库，避免误公开接口配置和演示数据。

## 2. 推送本地代码

进入项目目录：

```powershell
cd "C:\Users\ROOT\Desktop\00011873源码\ruanjianbei"
```

首次提交：

```powershell
git add .
git commit -m "Prepare Render free deployment"
git branch -M main
```

绑定 GitHub 仓库并推送，把下面地址替换成你自己的仓库地址：

```powershell
git remote add origin https://github.com/你的用户名/lingshan-ai-guide.git
git push -u origin main
```

## 3. 在 Render 创建免费服务

打开 Render Dashboard：

```text
https://dashboard.render.com/
```

选择：

```text
New + -> Blueprint
```

连接 GitHub，选择刚才推送的仓库。Render 会读取项目根目录的 `render.yaml`，自动创建免费 Web Service。

## 4. 填写环境变量

Render 创建时会提示填写这些 Secret：

```text
FLASK_SECRET_KEY
QIANFAN_APP_ID
QIANFAN_TOKEN
```

`FLASK_SECRET_KEY` 可以在 PowerShell 里生成：

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

`QIANFAN_APP_ID` 和 `QIANFAN_TOKEN` 填你的百度千帆配置。

## 5. 等待部署完成

部署成功后，Render 会给出访问地址：

```text
https://lingshan-ai-guide.onrender.com
```

后台测试账号：

```text
admin / 123456
```

## 6. 免费版注意事项

Render Free 服务空闲后可能休眠，首次访问会慢一些。

本项目当前使用 `lingshan_data/*.json` 做本地数据保存。Render 免费实例文件系统不适合作为长期数据库，重新部署或实例重启后，线上新增的聊天、订单、评分等数据可能丢失。比赛演示可以用；如果要长期运行，后续应迁移到 PostgreSQL 或外部对象存储。
