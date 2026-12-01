module top (a, b, r);
    parameter BITSIZE_IN  = 4; // single input bitsize
    parameter BITSIZE_OUT = BITSIZE_IN + 1;

    input  signed [BITSIZE_IN-1:0]  a, b;
    output signed [BITSIZE_OUT-1:0] r;

    assign r = a + b;

endmodule
