# 灵山胜境 AI 智慧导游平台云服务器部署

## 1. 服务器准备

推荐使用 Ubuntu 22.04 云服务器，开放安全组端口：

- 22：SSH 登录
- 80：HTTP 访问
- 443：HTTPS 访问，绑定域名后可开启

## 2. 本机一键上传部署

在 Windows PowerShell 中进入项目目录：

```powershell
cd "C:\Users\ROOT\Desktop\00011873源码\ruanjianbei"
```

执行：

```powershell
.\deploy\deploy_ubuntu.ps1 -HostName "服务器公网IP" -User "root"
```

如果已经绑定域名：

```powershell
.\deploy\deploy_ubuntu.ps1 -HostName "服务器公网IP" -User "root" -Domain "your-domain.com"
```

如果使用 SSH 密钥：

```powershell
.\deploy\deploy_ubuntu.ps1 -HostName "服务器公网IP" -User "root" -IdentityFile "C:\path\to\key.pem"
```

## 3. 配置线上密钥

部署完成后登录服务器，编辑环境变量：

```bash
sudo nano /etc/lingshan-ai.env
```

至少修改：

```bash
FLASK_SECRET_KEY=随机长字符串
QIANFAN_APP_ID=百度千帆应用ID
QIANFAN_TOKEN=百度千帆Token
```

重启服务：

```bash
sudo systemctl restart lingshan-ai
```

## 4. 常用运维命令

查看服务状态：

```bash
sudo systemctl status lingshan-ai --no-pager
```

查看日志：

```bash
sudo journalctl -u lingshan-ai -f
```

重启应用：

```bash
sudo systemctl restart lingshan-ai
```

检查 Nginx：

```bash
sudo nginx -t
sudo systemctl reload nginx
```

## 5. 访问地址

未绑定域名：

```text
http://服务器公网IP
```

已绑定域名：

```text
http://your-domain.com
```

后台测试账号：

```text
admin / 123456
```
