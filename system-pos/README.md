# System POS

Needs Node 18+. No npm install.

## 1. GitHub (on your PC, inside this folder)
Create an empty PRIVATE repository on GitHub, then:

    git init -b main
    git add .
    git commit -m "System POS"
    git remote add origin https://github.com/YOUR_NAME/system-pos.git
    git push -u origin main

## 2. VPS
    git clone https://github.com/YOUR_NAME/system-pos.git
    cd system-pos
    ss -ltn | grep 3400        # must print nothing (port is free)
    node server.js             # test, then Ctrl+C
    sudo npm i -g pm2
    pm2 start server.js --name system-pos
    pm2 save && pm2 startup    # run the command it prints

## 3. Tailscale (gives the https link)
    tailscale serve status     # check nothing else uses it first
    sudo tailscale serve --bg --https=8443 3400

Open https://YOUR-VPS-NAME.YOUR-TAILNET.ts.net:8443 in Chrome on a phone that has
Tailscale on, then menu > Add to Home screen.

## First login
SGH-03 / 2027 (admin). Delete/edit PIN: 2331.
To choose your own before the FIRST start: FIRST_PASS=... DELETE_PIN=... node server.js
(DELETE_PIN must be given on every start, e.g. DELETE_PIN=... pm2 start server.js)

## Backup
data/backup/ keeps 30 days. Copy it off the VPS now and then.

## If the admin loses his phone
On the VPS: pm2 stop system-pos, open data/db.json, set "device":"" and "token":"" for that user, then pm2 start system-pos.
