#!/bin/bash
# Uso: config/offloads.sh on|off
estado=$1
for c in cli r_wan r_bn srv; do
  for i in $(docker exec $c ls /sys/class/net | grep -v lo); do
    docker exec $c ethtool -K $i tso $estado gso $estado gro $estado
  done
done