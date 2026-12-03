"use client";
import React from "react";
import LoginForm from "../../components/LoginForm";
import Image from "next/image";
import Link from "next/link";
import { motion } from "framer-motion";

function LoginPage() {

  return (
    <div className="relative flex h-full w-full overflow-y-auto">
      <motion.div
        className="hidden h-full md:flex bg-white/30 rounded-r-[22%] flex-col justify-center items-center px-10 z-20"
        initial={{ x: "110%" }}
        animate={{ x: 0 }}
        transition={{ duration: 0.8 }}
        style={{ width: "50%" }}
      >
        <Link href="/home">
          <div className="w-36 h-36 mb-6 cursor-pointer">
            <Image src="/livehunt-icon.svg" alt="LiveHunt" width={250} height={250} priority />
          </div>
        </Link>
        <h1 className="text-white text-4xl font-bold mb-8">LiveHunt</h1>
        <p className="text-white/80  text-xl mb-12 font-semibold text-center px-12 font-sans">
          Bạn chưa có tài khoản? Hãy đăng ký để trãi nghiệm mua sắm tốt nhất.
        </p>
        <Link href="/authentication/register">
          <button className="mt-4 border text-white font-semibold shadow-lg cursor-pointer shadow-gray-800 px-10 py-2.5 bg-gradient-to-r from-momo via-momo-accent to-momo rounded-full text-base uppercase animate-zoom-custom">
            Đăng ký
          </button>
        </Link>
      </motion.div>

      <div className="w-full md:w-1/2 min-h-full flex items-center justify-center relative z-10">
          <motion.div
            className="my-auto w-full max-w-lg px-4 py-5 lg:p-8"
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.5 }}
          >
            <React.Suspense fallback={null}>
              <LoginForm />
            </React.Suspense>
          </motion.div>
      </div>
    </div>
  );
}

export default LoginPage;
