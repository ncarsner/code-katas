function isPowerOfTwo(n) {
    return (n & (n - 1)) === 0
}

function isPowerOfTwoCorrect(n) {
    return n > 0 && (n & (n - 1)) === 0
}

for (const n of [8, 6, 0, -(2 ** 31)]) {
    console.log(`${n}: ${isPowerOfTwo(n)} - ${isPowerOfTwoCorrect(n)}`)
}

const number = -(2 ** 31)
console.log(`Number unchanged after subtracting 1: ${number - 1 === number}`)

const bigint = -(2n ** 31n)
console.log(`Exact BigInt result: ${bigint - 1n}`)
console.log(`Wrapped as signed 32-bit: ${BigInt.asIntN(32, bigint - 1n)}`)
