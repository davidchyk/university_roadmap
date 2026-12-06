/*
 * Parallel and distributed computing. Laboratory work 5, variant 16.
 * Davydchuk Artem, IO-41, 2026. C17 + MPI. P=8, star centered at T2.
 * a = min(C*MZ) + max(D*(MX*MR)). T_i has MPI rank i-1.
 * Input: T1 -> C; T2 -> MX; T3 -> MR,D,MZ (ordered groups in task).
 * Output: T2 -> a. Every application message follows a star edge.
 */
#include <mpi.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define P 8
#define HUB 1
#define SOURCE 2
#define AT(a,i,j,n) ((a)[(size_t)(i)*(n)+(j)])
typedef long long value;
enum { READY=10, START=11, INPUT_C=20, INPUT_R=21, BLOCK=30, RESULT=40 };

static void fail(const char *text) {
    fprintf(stderr, "%s\n", text);
    MPI_Abort(MPI_COMM_WORLD, 1);
    exit(1);
}
static value *alloc_values(size_t count) {
    value *p = calloc(count ? count : 1, sizeof(*p));
    if (!p) fail("Not enough memory");
    return p;
}
/* Blocking standard/synchronous send. The latter tests deadlock freedom. */
static void send_values(const value *buf, int count, int dst, int tag,
                        MPI_Comm star, int synchronous) {
    int rank;
    MPI_Comm_rank(star, &rank);
    if (rank != HUB && dst != HUB) fail("Non-star send");
    if (synchronous) MPI_Ssend(buf,count,MPI_LONG_LONG_INT,dst,tag,star);
    else MPI_Send(buf,count,MPI_LONG_LONG_INT,dst,tag,star);
}
static void receive_values(value *buf,int count,int src,int tag,MPI_Comm star) {
    int rank, actual;
    MPI_Status status;
    MPI_Comm_rank(star, &rank);
    if (rank != HUB && src != HUB) fail("Non-star receive");
    MPI_Recv(buf,count,MPI_LONG_LONG_INT,src,tag,star,&status);
    MPI_Get_count(&status,MPI_LONG_LONG_INT,&actual);
    if (actual != count) fail("Unexpected message size");
}
/* ones: control/benchmark input; mixed: reproducible values in [-3,3]. */
static value element(int object,int i,int j,int mixed) {
    return mixed ? ((object*11+i*7+j*3+i*j*2+i*i)%7)-3 : 1;
}
static void fill(value *a,int rows,int cols,int object,int mixed) {
    for(int i=0;i<rows;i++)
        for(int j=0;j<cols;j++) AT(a,i,j,cols)=element(object,i,j,mixed);
}
/* Pack C(N), D(N), MX(N*N), MZ_H(N*H), MR_H(N*H) in one message. */
static void pack(value *buf,const value *C,const value *raw,const value *MX,
                 int n,int begin,int h) {
    size_t nn=(size_t)n*n;
    memcpy(buf,C,(size_t)n*sizeof(value));
    memcpy(buf+n,raw,(size_t)n*sizeof(value));
    memcpy(buf+2*n,MX,nn*sizeof(value));
    value *mz=buf+2*n+nn, *mr=mz+(size_t)n*h;
    for(int i=0;i<n;i++) for(int j=0;j<h;j++) {
        AT(mz,i,j,h)=raw[n+(size_t)i*n+begin+j];
        AT(mr,i,j,h)=raw[n+nn+(size_t)i*n+begin+j];
    }
}
/* Mathematical algorithm, steps 1-5, only local process memory. */
static void compute(const value *buf,int n,int h,value result[2]) {
    const value *C=buf, *D=C+n, *MX=D+n;
    const value *MZ=MX+(size_t)n*n, *MR=MZ+(size_t)n*h;
    value *V=alloc_values(h), *W=alloc_values(h);
    value *MY=alloc_values((size_t)n*h);
    /* 1. V_H = C*MZ_H: vector of H elements. */
    for(int i=0;i<n;i++) for(int j=0;j<h;j++)
        V[j]+=C[i]*AT(MZ,i,j,h);
    /* 2. MY_H = MX*MR_H: matrix N by H. */
    for(int i=0;i<n;i++) for(int k=0;k<n;k++) {
        value x=AT(MX,i,k,n);
        for(int j=0;j<h;j++) AT(MY,i,j,h)+=x*AT(MR,k,j,h);
    }
    /* 3. W_H = D*MY_H: vector of H elements. */
    for(int i=0;i<n;i++) for(int j=0;j<h;j++)
        W[j]+=D[i]*AT(MY,i,j,h);
    /* 4,5. Local minimum and maximum. */
    result[0]=LLONG_MAX; result[1]=LLONG_MIN;
    for(int j=0;j<h;j++) {
        if(V[j]<result[0]) result[0]=V[j];
        if(W[j]>result[1]) result[1]=W[j];
    }
    free(V); free(W); free(MY);
}
int main(int argc,char **argv) {
    MPI_Init(&argc,&argv);
    int rank,size;
    MPI_Comm_rank(MPI_COMM_WORLD,&rank);
    MPI_Comm_size(MPI_COMM_WORLD,&size);
    if(size!=P) fail("Run with exactly 8 MPI processes");
    int n=argc>1 ? atoi(argv[1]) : 8;
    int mixed=argc>2 && strcmp(argv[2],"mixed")==0;
    int repeat=argc>3 ? atoi(argv[3]) : 1;
    int synchronous=argc>4 && strcmp(argv[4],"sync")==0;
    if(n<1 || n>4000 || repeat<1 || repeat>10000)
        fail("Usage: lab5 N(1..4000) [ones|mixed] [repeat] [sync]");
    if(argc>2 && strcmp(argv[2],"mixed") && strcmp(argv[2],"ones"))
        fail("Input mode must be ones or mixed");
    /* index contains CUMULATIVE degrees, not individual degrees. */
    int index[P],edges[2*(P-1)],e=0;
    for(int r=0;r<P;r++) {
        if(r==HUB) { for(int q=0;q<P;q++) if(q!=HUB) edges[e++]=q; }
        else edges[e++]=HUB;
        index[r]=e;
    }
    MPI_Comm star;
    MPI_Graph_create(MPI_COMM_WORLD,P,index,edges,0,&star);
    int begin=rank*n/P, end=(rank+1)*n/P, h=end-begin;
    size_t nn=(size_t)n*n;
    int count=(int)(nn+2*(size_t)n*h+2*n);
    for(int run=1;run<=repeat;run++) {
        /* READY/START: measurement starts before input and data transfers. */
        double started=0;
        if(rank==HUB) {
            for(int q=0;q<P;q++) if(q!=HUB)
                receive_values(NULL,0,q,READY,star);
            started=MPI_Wtime();
            for(int q=0;q<P;q++) if(q!=HUB)
                send_values(NULL,0,q,START,star,synchronous);
        } else {
            send_values(NULL,0,HUB,READY,star,synchronous);
            receive_values(NULL,0,HUB,START,star);
        }
        value *buf=alloc_values(count);
        /* T1 steps 1,2: input C and forward it to T2. */
        if(rank==0) {
            value *C=alloc_values(n); fill(C,n,1,1,mixed);
            send_values(C,n,HUB,INPUT_C,star,synchronous); free(C);
        }
        /* T3 steps 1,2: input D, MZ, MR; send one packed input message. */
        if(rank==SOURCE) {
            value *raw=alloc_values(n+2*nn);
            fill(raw,n,1,2,mixed);
            fill(raw+n,n,n,4,mixed); fill(raw+n+nn,n,n,5,mixed);
            send_values(raw,(int)(n+2*nn),HUB,INPUT_R,star,synchronous);
            free(raw);
        }
        /* T2 steps 1-4: input MX, receive inputs, distribute column blocks. */
        if(rank==HUB) {
            value *C=alloc_values(n), *raw=alloc_values(n+2*nn);
            value *MX=alloc_values(nn); fill(MX,n,n,3,mixed);
            receive_values(C,n,0,INPUT_C,star);
            receive_values(raw,(int)(n+2*nn),SOURCE,INPUT_R,star);
            for(int q=0;q<P;q++) {
                int b=q*n/P, width=(q+1)*n/P-b;
                int length=(int)(nn+2*(size_t)n*width+2*n);
                value *out=q==HUB ? buf : alloc_values(length);
                pack(out,C,raw,MX,n,b,width);
                if(q!=HUB) {
                    send_values(out,length,q,BLOCK,star,synchronous);
                    free(out);
                }
            }
            free(C); free(raw); free(MX);
        } else receive_values(buf,count,HUB,BLOCK,star);
        value extrema[2];
        compute(buf,n,h,extrema); free(buf);
        /* T2 steps 10-12: collect pairs, reduce, output a. */
        if(rank==HUB) {
            for(int q=0;q<P;q++) if(q!=HUB) {
                value pair[2]; receive_values(pair,2,q,RESULT,star);
                if(pair[0]<extrema[0]) extrema[0]=pair[0];
                if(pair[1]>extrema[1]) extrema[1]=pair[1];
            }
            value a=extrema[0]+extrema[1];
            double seconds=MPI_Wtime()-started;
            if(!mixed && a!=(value)n*n+n) fail("Wrong all-ones result");
            printf("N=%d P=%d mode=%s run=%d min=%lld max=%lld a=%lld seconds=%.9f\n",
                   n,P,mixed?"mixed":"ones",run,extrema[0],extrema[1],a,seconds);
            fflush(stdout);
        } else send_values(extrema,2,HUB,RESULT,star,synchronous);
    }
    MPI_Comm_free(&star);
    MPI_Finalize();
    return 0;
}
