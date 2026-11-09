package main

import (
	"encoding/binary"
	"math"
	"testing"
)

func TestLabLinkBandwidth(test *testing.T) {
	for _, testCase := range []struct {
		input string
		want  float64
	}{
		{"750000000", 750000000},
		{"25000000000", 24999999488},
	} {
		communities, err := lbParser([]string{"lb", "65001", testCase.input})
		if err != nil || len(communities) != 1 {
			test.Fatalf("parse %s: %v, %v", testCase.input, communities, err)
		}
		encoded, err := communities[0].Serialize()
		if err != nil || len(encoded) != 8 {
			test.Fatalf("serialize: %x, %v", encoded, err)
		}
		if binary.BigEndian.Uint16(encoded[2:4]) != 65001 {
			test.Fatalf("wrong ASN: %x", encoded)
		}
		if encoded[0] != 0x40 || encoded[1] != 4 {
			test.Fatalf("wrong link bandwidth community type: %x", encoded)
		}
		bandwidth := math.Float32frombits(binary.BigEndian.Uint32(encoded[4:8]))
		if float64(bandwidth) != testCase.want {
			test.Fatalf("bandwidth %v, want %v", bandwidth, testCase.want)
		}
	}
	for _, args := range [][]string{nil, {"lb"}, {"lb", "65001"}, {"lb", "65001", "1", "2"}} {
		if _, err := lbParser(args); err == nil {
			test.Fatalf("accepted incomplete or extra arguments: %v", args)
		}
	}
}
