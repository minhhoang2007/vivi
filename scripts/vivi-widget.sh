#!/data/data/com.termux/files/usr/bin/bash
# Home-screen button for Termux:Widget: tap it, speak, and Vivi acts and answers.
bash ~/start_server.sh >/dev/null
python ~/vivi.py --once
sleep 2
